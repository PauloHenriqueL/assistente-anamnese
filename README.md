# Anamnese 4.2

Assistente de escrita clínica que gera, seção por seção, o texto de laudos neuropsicológicos com IA, confere o texto contra as anotações da psicóloga e aprende com as avaliações dela.

> **In English:** a Django app that drafts the anamnesis section of neuropsychological reports with an LLM. Every draft is checked by a second model call for missing facts and unsupported claims, rewritten once if needed, and versioned. The psychologist rates each paragraph; approved paragraphs are stored with their source notes and fed back as few-shot examples, while the reasons behind rejections become prompt reinforcements.

## O problema

Uma neuropsicóloga usava um chat de IA para transformar anotações de entrevista em texto de laudo. O resultado variava de uma conversa para outra. Ela reclamava de três coisas: parágrafos curtos que perdiam detalhes, informações inventadas e texto sem ordem cronológica. Revendo conversas reais, apareceram mais dois padrões: a IA enfeitava o texto quando só devia revisá-lo, e trocava o nome da paciente por apelidos para não repetir palavras.

O critério de um bom parágrafo é dela. Por isso o sistema não tenta adivinhar a qualidade: ele confere o que dá para conferir e aprende o resto com as avaliações.

## Como funciona

1. A psicóloga cria o laudo e envia a anamnese anotada em PDF, Word ou texto.
2. Ela escolhe a seção em que quer trabalhar: descrição da demanda, anamnese, dados complementares e entrevistas clínicas, observação clínica, relação entre testes e relatos, hipóteses diagnósticas ou recomendações. Cada seção tem a própria conversa e recebe como base as seções anteriores.
3. A IA gera a seção inteira, com um parágrafo por tema e numa ordem fixa. A resposta vem num formato estruturado, em que cada parágrafo traz o tema e os trechos das anotações que o sustentam.
4. Uma segunda chamada confere cada parágrafo contra as anotações. Ela lista o que ficou de fora e as frases sem apoio.
5. Se houver problema, só os parágrafos afetados são reescritos, uma única vez. O que ainda sobrar aparece como aviso na tela.
6. Ela pede ajustes em conversa livre. Cada ajuste vira uma nova versão do parágrafo, sem mexer nos outros.
7. Quando ela cola um texto próprio para revisar, o sistema mede quanto a IA mudou. Se a revisão alterar demais as palavras dela sem pedido de acréscimo, o texto é refeito.
8. Cada parágrafo pode ser marcado como bom ou ruim. Um parágrafo aprovado vira par de exemplo, junto com as anotações de origem. Um reprovado pede o motivo, e os motivos frequentes viram regras extras no prompt.

## Decisões técnicas

- **Resposta estruturada em vez de texto solto.** Os parágrafos são identificados de forma confiável, podem ser versionados e ligados à anotação de origem.
- **Verificação por uma segunda chamada.** A completude e a falta de invenção são conferidas pelo sistema, e não pela usuária.
- **Exemplos escolhidos por tema e, se ligado, pela semelhança com o caso, sem banco vetorial.** Na configuração `E`, os pares de cada tema vêm na ordem da semelhança entre o trecho de origem deles e as anotações do caso. Cada trecho vira um vetor uma vez só, guardado no próprio exemplo, e a comparação é feita no código: com algumas centenas de pares, é instantânea. O pgvector fica para quando houver milhares.
- **Contexto curto e fixo.** Cada chamada leva a anamnese, a versão atual da seção e as últimas mensagens. Isso evita que a IA se afaste das regras em conversas longas.
- **Geração em segundo plano que se recupera sozinha.** Com modelos que pensam, uma resposta leva minutos. A tela não espera: a mensagem fica pendente no banco, que funciona como fila, e a geração roda em segundo plano dando sinal de vida. Se o servidor reiniciar no meio, a geração é retomada do zero, até três vezes, sem duplicar texto. Sem Redis nem Celery: para uma usuária, o Postgres basta.
- **Tela que aguenta queda de conexão.** Envio, like e edição tentam de novo quando a rede cai ou o servidor está reiniciando, o servidor ignora o reenvio repetido, e o erro aparece num recado discreto, sem `alert()`. O rascunho da mensagem fica guardado no navegador.
- **Provedor intercambiável.** OpenAI ou Gemini, escolhidos por uma variável de ambiente, com novas tentativas automáticas quando o serviço está sobrecarregado.
- **Regras aprendidas.** Quando a gestora edita um texto da IA ou comenta um "Não gostei", a IA propõe uma regra de escrita. A regra aparece em Avaliações, e só vale nos próximos textos depois que a gestora aprova, podendo corrigir ou descartar.
- **Gestores e analistas.** Só gestor avalia: os likes, deslikes e edições dos gestores formam o padrão que a IA segue para todo mundo. Analista escreve os laudos sem avaliar, e a edição dele só salva o texto. O gestor abre, avalia e edita os laudos dos analistas vinculados a ele. O papel e o gestor responsável de cada pessoa ficam na página do usuário, em `/admin/`; quem não tem papel marcado é analista.
- **Acesso e isolamento.** Toda página exige login. Cada laudo tem dona, e um laudo que a pessoa não alcança (não é dela nem de um analista dela) responde como se não existisse. O login bloqueia por 15 minutos depois de 5 senhas erradas, e em produção só há HTTPS, cookies seguros e HSTS.
- **Sigilo.** Nenhum dado de paciente real está no repositório. Os laudos de referência ficam só na máquina local, e o repositório traz exemplos fictícios.

A entrevista de requisitos e todas as decisões estão em [demandas.md](demandas.md).

## Tecnologias

Python 3.12, Django 5, SDKs da OpenAI e do Google Gen AI, Pydantic para os formatos de resposta, pypdf e python-docx para ler as anotações. O front-end é HTML e CSS puros com um pouco de JavaScript, sem etapa de build.

## Estrutura

| Arquivo | Papel |
|---|---|
| `laudos/servico.py` | fluxo de geração, verificação, reescrita e versões |
| `laudos/prompt.py` | prompt fixo da seção e da verificação |
| `laudos/gemini.py` | chamadas à IA, formatos de resposta e novas tentativas |
| `laudos/exemplos.py` | escolha de exemplos e reforços vindos das avaliações |
| `laudos/temas.py` | temas, ordem e tamanho mínimo dos parágrafos |
| `laudos/tests.py` | testes com a IA simulada, que nunca chamam a rede |

## Produção

Render, plano pago (Starter, gerenciado pelo `render.yaml`), com Postgres do Neon via `DATABASE_URL`. O plano gratuito não serve: ele dorme sem uso e derruba a geração no meio.

- O Gunicorn roda um processo com várias threads (`gunicorn.conf.py`).
- O Render só promove um deploy quando `/saude/` responde. A rota responde sem login e **não consulta o banco**: o Render bate nela o dia todo, e uma consulta por batida impedia o Neon de dormir (banco acordado 24/7, pago).
- As conexões com o Neon são conferidas antes do uso e mantidas com keepalive, porque ele fecha conexões paradas enquanto a IA pensa.
- Os erros vão para o console e aparecem nos logs do Render.

## Rodar localmente

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env          # coloque a chave da OpenAI em OPENAI_API_KEY
.venv/bin/python manage.py migrate
.venv/bin/python manage.py createcachetable
.venv/bin/python manage.py garantir_admin      # cria o administrador a partir de ADMIN_USUARIO e ADMIN_SENHA
.venv/bin/python manage.py carregar_exemplos
.venv/bin/python manage.py criar_demo       # laudo fictício para ver as telas sem gastar a chave
.venv/bin/python manage.py runserver
```

Abra http://127.0.0.1:8000 e entre com o administrador. Novas usuárias são criadas em `/admin`, em Usuários. Para ver os modelos que a chave libera, rode `.venv/bin/python manage.py listar_modelos`.

## Testes

```bash
.venv/bin/python manage.py test laudos
```

Os testes simulam a IA. Uma trava faz qualquer teste falhar se tentar chamar a API de verdade.
