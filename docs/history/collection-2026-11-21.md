# Nós com cadeia pronta e atividade posterior à abertura

Use os scripts normais do lab, a partir de `fellowship`, com a `.venv` existente.
Nenhuma compilação nova de Bitcoin é necessária.

## O que muda

- `--node-start-profile mixed`: os três primeiros nós recebem a mesma cadeia via
  RPC local **antes de qualquer conexão P2P**. O lab verifica tip, altura e IBD=false.
  Cada nó mantém sua própria wallet/chaves; não há cópia de wallet, addrman ou
  banco LevelDB aberto. Os processos continuam sendo novos: a pré-carga ocorre
  no preparo, antes de entrarem na rede, não por restauração de um disco mainnet.
- Os outros dois começam do genesis. No comando abaixo, sincronizam **antes** da
  captura. As reconexões/churn durante a captura ocorrem entre nós com cadeia pronta.
  O antigo `--coverage-profile` continua disponível para IBD durante a medição,
  mas é omitido aqui para estudar tráfego estabelecido.
- `--steady-state-coverage`: prepara uma cadeia regtest de 800 blocos, incluindo
  blocos históricos com transações. Um receptor já sincronizado poda corpos
  históricos, preservando headers/chainstate e o tip. `getblockfrompeer` recupera
  30 blocos distintos ao longo de uma hora, em conexões v2 com pelo menos 120 s.
  `prune=1` e `fastprune=1` se aplicam só ao receptor tank-0002 na configuração
  copiada para a execução. Os servidores permanecem sem poda.
- Há um teste de transferência real **antes da captura**, para falhar cedo se os
  RPCs/configuração não funcionarem. Durante a captura, a confirmação exige corpo
  disponível e aumento de bytes de mensagens `block` no mesmo peer.
- Transações normais continuam distribuídas no tempo. A aceitação exige sucesso
  de envio e mensagens recebidas `inv`, `getdata`, `tx` e `block` nos três terços
  da medição. As transferências históricas controladas também precisam completar
  a quantidade planejada e cobrir os três terços.

As requisições históricas são **cobertura controlada de classe**, não uma frequência
representativa da mainnet nem relay de um novo tip. A mineração exponencial e o
relay normal de blocos/compact blocks continuam; a cobertura não minera blocos
extras durante a medição nem desconecta o receptor para provocar IBD.

## Próxima leva: 18 capturas de 30 minutos

Sugestão inicial: **18 capturas**, com os três perfis de tamanho equilibrados.
A divisão aleatória entre treino e teste fica no ML, agrupada por execução para
não misturar janelas do mesmo fluxo entre partições. São até 540 transferências
históricas verificadas, além do tráfego normal. A quantidade é uma etapa prática,
não garantia de representatividade; verifique suporte por classe e erros por ruído.

```bash
source .venv/bin/activate
minikube start
kubectl cluster-info --request-timeout=10s

python bip324-traffic-lab/scripts/run_training_captures.py 18 \
  --duration 30 --seed-prefix ml-steady-v1 \
  --node-start-profile mixed --steady-state-coverage \
  --noise-profile background-heavy --block-profile mixed \
  --timing-profile spaced \
  --bitcoin-image bip324-traffic-lab-bitcoin:31.99.0-baseline \
  --p2p-port-mode fixed --dataset-purpose training \
  --max-wall-minutes 0 \
  --output-dir bip324-traffic-lab/results-training-steady-v1
```

O comando faz as capturas em sequência e pula as já aceitas com configuração
compatível. Meia hora é a medição; preparo/coleta levam tempo adicional. Pode
interromper e repetir o mesmo comando; a captura incompleta precisa ser refeita.
Use os novos prefixos/diretórios: a assinatura do código mudou, portanto não
retome um batch antigo com estes scripts. Dados anteriores não são alterados.

O modo exige ao menos 10 minutos, para distribuir a cobertura no tempo.
Não foi executada nenhuma captura longa para validar esta mudança.

## Auditoria

Além dos PCAPs/logs habituais, cada execução guarda `chain-bootstrap.json[l]`,
`full-block-events.jsonl`, `transaction-events.jsonl` e `activity-coverage.json`.
`metadata.json` registra estados dos nós, origem da cadeia e cobertura efetiva.
São artefatos de validação; não devem entrar como features do ML.

Testes: suíte unitária e teste opt-in `tests.test_preloaded_chain_integration`
usando a imagem real, em contêiner descartável sem rede externa, com três Core
processes no loopback. Verifica pré-carga, wallet independente, poda, resposta
`block` por v2 e sincronização separada do nó inicialmente vazio; não gera PCAP.

## Seeds aleatórias persistidas

Antes de iniciar qualquer captura, o batch gera seeds de 128 bits com a fonte
aleatória do sistema (`secrets.token_hex(16)`) e salva `batch-seeds.json` no diretório
de resultados. A gravação é atômica, com lock e fsync. Ao retomar ou aumentar a
quantidade, reutiliza posições existentes e sorteia somente as novas.

`ml-steady-v1-001` etc. são identificadores legíveis, mantidos no campo `seed` por
compatibilidade com o preparo de ML. A seed efetiva está em `random_seed` no
manifesto e no `metadata.json`; ela controla tráfego Bitcoin, bootstrap e ruídos.
As seeds internas derivadas continuam determinísticas para permitir repetição.
Seeds diferentes não garantem PCAPs independentes nem substituem variação de cenários.

Execuções antigas aceitas mantêm suas seeds e proveniência, sem reescrever dados.
Uma captura interrompida é refeita com a mesma seed aleatória. Preserve o manifesto.
O prefixo em outro diretório não produz a mesma seed: em comparações pareadas,
reutilize explicitamente o valor salvo com `run_simulation.py --random-seed`.

## Ajuste de ritmo — 30 minutos

O batch ml-steady-v1 foi reconfigurado antes de ter capturas aceitas: 30 minutos,
perfil `spaced`, mesmas 18 seeds aleatórias. A primeira tentativa interrompida
permanece preservada e será refeita. O manifesto registra a configuração anterior.
`--reconfigure-pending` permite esse ajuste explicitamente, mas recusa batches
com capturas aceitas, que exigem outro prefixo.

`spaced` sorteia intervalos uniformes de 120 a 180 segundos entre minerações
(média 150 s), além do custo de execução. Isso evita intervalos muito curtos,
mas não reproduz a distribuição exponencial da mainnet. Transações continuam
em intervalos de 2–9 s, e a carga de transações por bloco é distribuída conforme
a nova média. Conexões transitórias adotam os tempos longos do perfil mainnet,
com abertura a cada 60–600 s. O financiamento inicial usa 512 UTXOs por wallet.

A cobertura histórica mantém 30 transferências por captura de 30 minutos,
distribuídas entre 10% e 90% da medição em peers com idade mínima de 120 s.
Essas transferências não mineram blocos extras. O plano total continua sendo
até 540 transferências completas verificadas, além de cerca de 12 novos blocos
por captura (quantidade nominal, não garantida).
