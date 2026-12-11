# Atividade variável sem fases por mensagem

O perfil opt-in `--activity-profile varied-v1` usa a mesma geração para todas as
capturas, sem consultar o destino de treino/teste, rótulos preparados ou resultados
do modelo. A separação de treino/teste é feita depois, por captura completa; uma
captura não pode fornecer janelas aos dois lados. O padrão `legacy` foi preservado.

## Mudanças

- Cada emissor de transações passa a ter um relógio próprio, com chegadas
  exponenciais. A cadência média parte da probabilidade de envio anterior do nó,
  com fator inicial aleatório de 0,75–1,25.
- A taxa de cada emissor e a de transações de carga variam independentemente:
  log-fator persistente `0.65 * anterior + Normal(0, 0.55)`, limitado a ±1,1,
  atualizado em oportunidades de envio com prazo exponencial médio de 60 segundos.
  Esse prazo não é um interruptor em tempo real: é reavaliado na próxima chegada.
- A atividade nunca entra num estado programado de desligamento. São possíveis
  intervalos longos por sorteio. A ordem de processamento dos emissores e o
  destinatário de cada pagamento também variam. O loop RPC continua sequencial,
  com espera de um segundo: os prazos são aproximados, não eventos simultâneos.
- A carga para formar blocos tem seu próprio relógio e continua gerando pagamentos
  com números variados de saídas. Não há uma rodada coletiva obrigatória de todos
  os emissores nem uma rajada programada imediatamente antes da mineração.
- Pedidos de blocos históricos mantêm sua finalidade de cobertura controlada,
  mas o total varia entre 70% e 100% do orçamento anterior (21–30 numa captura de
  30 minutos). Os horários são sorteados e ordenados, sem slots regulares. Mantém-se
  um horário sorteado em cada terço para cumprir a validação existente; os demais
  se distribuem pela janela útil. Essa restrição ainda é artificial e documentada.
- Mineração, conexões transitórias, transações e buscas históricas continuam
  sobrepostas, sem fases exclusivas por mensagem. `--timing-profile spaced`
  continua sorteando intervalos de mineração entre 120 e 180 segundos.

Todas as escolhas derivam das seeds salvas. O perfil e parâmetros iniciais vão
para `metadata.json`; os eventos de transação e blocos continuam nos arquivos
existentes. Os valores são sintéticos, não ajustados a medições da mainnet.

Não há garantia de mais mensagens em número absoluto em toda seed, nem de uma
janela exclusiva por tipo: `inv`, `getdata` e `tx` são relacionados pelo Core e podem
coexistir nos 250 ms da preparação. O perfil busca variar densidade, emissores e
coocorrências sem impor mensagens artificiais. Nenhum rótulo ambíguo é convertido
em uma classe isolada. As verificações existentes de mensagens recebidas por terço
e de falhas das carteiras continuam ativas. A cobertura por classe deve ser
auditada após o preparo, sem descartar silenciosamente misturas difíceis.

Código: `src/bip324_traffic_lab/variable_activity.py`, `BitcoinTrafficGenerator.run_until()` em
`src/bip324_traffic_lab/workload.py`, e `SteadyStateCoverage.begin()` em
`src/bip324_traffic_lab/preloaded_chain.py`. Os testes usam tempo virtual e RPCs simulados;
nenhuma captura longa foi executada para validar a integração deste perfil.

## Dez capturas com as mesmas regras

Na raiz `fellowship`, usando o cluster existente:

```bash
source .venv/bin/activate
python bip324-traffic-lab/scripts/run_training_captures.py 10 \
  --duration 30 --seed-prefix ml-varied-delay-v1 \
  --noise-profile background-heavy --block-profile mixed \
  --timing-profile spaced --node-start-profile mixed \
  --steady-state-coverage --network-profile shared-delay-v1 \
  --activity-profile varied-v1 \
  --bitcoin-image bip324-traffic-lab-bitcoin:31.99.0-baseline \
  --p2p-port-mode fixed --dataset-purpose training \
  --max-wall-minutes 60 \
  --output-dir bip324-traffic-lab/results-training-varied-delay-v1
```

Use prefixo/pasta novos para não misturar com o workload anterior. O batch registra
o perfil na configuração e recusa retomadas incompatíveis. Repetir o mesmo comando
pula capturas aceitas e conserva as seeds. `--max-wall-minutes 0` executa as dez
sequencialmente sem limite total de sessão; cada captura continua com 30 minutos.
`training` permite que o conjunto participe de um split de ML; não significa que
todas as capturas devam entrar no ajuste dos pesos. Não existe tráfego diferente
para capturas que depois serão reservadas ao teste.
