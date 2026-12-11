# Atrasos compartilhados por Bitcoin e tráfego de fundo

`--network-profile shared-delay-v1` é um controle adicional do experimento.
Não altera o perfil padrão `legacy`, os dados anteriores ou suas configurações.
Ele testa se diferenças de latência entre famílias de tráfego ajudaram os modelos
treinados no perfil anterior. As primeiras capturas devem ser **validation-only**:
avaliar os checkpoints atuais antes de considerar qualquer retreino.

## O que muda

- Cada pod recebe atraso de saída base sorteado entre **5 e 150 ms**. Isso inclui
  os cinco Bitcoin Core, clientes e servidores HTTP/HTTPS, Tor e seus relays,
  torrent, streaming e clientes/servidores obfs4-shaped. A distribuição é a mesma
  independentemente da aplicação. O observador não recebe esse tratamento.
- O jitter configurado por pod equivale a **10–25% do atraso base**, com correlação
  de 25% no netem. O atraso varia entre pacotes; a base não é ressorteada por conexão.
- Uma fila FIFO filha preserva a ordem dos pacotes. Há limite de 10.000 pacotes;
  não há perda aleatória ou limite de banda explicitamente configurados. Uma fila
  cheia ainda pode descartar pacotes. O RTT incorpora os atrasos das duas pontas.
- A seed aleatória de 128 bits é persistida pelo batch. Ela determina os parâmetros
  por nome de pod; não determina exatamente a realização aleatória interna do kernel.
  O registro de `tc qdisc show` inclui a configuração efetivamente instalada.

Os parâmetros são sintéticos: não representam uma distribuição medida de usuários
da Internet. A configuração é por saída do pod, não por enlace, rota ou conexão.
Não reproduz congestionamento, assimetria de rotas, acesso residencial ou capacidade
variável. É um controle de latência e jitter com TCP real, mais limitado que uma WAN.
As limitações de temporização e TCP do netem constam no [manual](https://man7.org/linux/man-pages/man8/tc-netem.8.html).

## Código e validação

- `src/bip324_traffic_lab/network.py`: sorteio comum, comandos netem/FIFO e
  transformação dos manifests. Background usa init containers antes dos waits;
  Bitcoin usa o sidecar existente, substituído apenas na cópia da execução.
- `deploy/hooks/noise-generator/plugin.py`: renderiza o chart, injeta o tratamento em
  todos os pods e instala um chart congelado. Funciona sem depender das diferentes
  APIs de post-renderer do Helm 3 e 4; mantém os scripts ConfigMap e os waits originais.
- `src/bip324_traffic_lab/simulation.py`: seleciona o perfil, confirma aplicação nos pods
  antes da captura e salva `network_profile`, `shared_network_conditions`, logs
  do shaper e imagens de init containers no metadata/provenance.
- `src/bip324_traffic_lab/campaign.py`: persiste o perfil na configuração do batch,
  conserva as seeds e pula execuções já aceitas. Use prefixo e pasta novos.
- `tests/test_shared_network.py`: determinismo, cobertura dos pods, preservação
  dos scripts e configuração de pruning, e rejeição se o shaper não for confirmado.

Foram verificados a renderização Helm e os comandos netem/FIFO em uma interface
descartável, além dos testes do lab. **Não foi executada uma simulação Warnet
completa para este perfil**; a primeira captura ainda valida essa integração.
PyYAML foi instalado no `.venv` da raiz e adicionado às dependências do lab.

## Gerar três capturas novas

Na raiz `fellowship`, com o cluster já disponível:

```bash
source .venv/bin/activate
python bip324-traffic-lab/scripts/run_training_captures.py 3 \
  --duration 30 --seed-prefix ml-shared-delay-v1 \
  --noise-profile background-heavy --block-profile mixed \
  --timing-profile spaced --node-start-profile mixed \
  --steady-state-coverage --network-profile shared-delay-v1 \
  --bitcoin-image bip324-traffic-lab-bitcoin:31.99.0-baseline \
  --p2p-port-mode fixed --dataset-purpose validation-only \
  --max-wall-minutes 60 \
  --output-dir bip324-traffic-lab/results-validation-shared-delay-v1
```

`spaced` mantém intervalos de bloco entre 120 e 180 segundos. O perfil mixed mantém
nós com cadeia pré-carregada e nós que precisam sincronizar, além do minerador.
O limite de sessão de 60 minutos normalmente admite uma captura por chamada;
repita o comando para continuar. Para completar as três sequencialmente sem limite
total de sessão, use `--max-wall-minutes 0`.
Cada captura continua durando 30 minutos. A margem de startup/cleanup é separada.

## Preparar e avaliar sem retreinar

```bash
python -m bip324_traffic_ml prepare-accepted \
  --lab-root bip324-traffic-lab/results-validation-shared-delay-v1 \
  --seed-prefix ml-shared-delay-v1 \
  --features-root bip324-traffic-ml/artifacts/features/shared-delay-v1 \
  --output-dir bip324-traffic-ml/data-shared-delay-v1

python bip324-traffic-ml/experiments/timing-sensitivity-20261126/evaluate_fresh.py \
  --data-dir bip324-traffic-ml/data-shared-delay-v1 \
  --output-dir bip324-traffic-ml/artifacts/evaluation/shared-delay-v1-frozen
```

A avaliação usa os mesmos quatro checkpoints do teste de sensibilidade, em CPU
com duas threads: XGBoost/CNN offline e XGBoost/CNN causais. Não ajusta pesos ou
limiares. Recusa capturas sem marcação validation-only e sobreposição com as seeds
de treinamento. Saídas existentes não são substituídas; se adicionar novas capturas,
use outro diretório de saída para a nova avaliação acumulada.

Há métricas separadas por atividade e de Bitcoin versus ruído, por janela e por
conexão, incluindo falsos positivos e negativos. Janelas de atividade ambígua entram
na avaliação binária quando o transporte é conhecido; ficam fora da avaliação por
atividade. A decisão por conexão é voto majoritário das janelas (empate positivo),
não uma política de bloqueio precoce. A inferência recebe apenas as features
permitidas; IPs, portas, logs e família de ruído servem à preparação/avaliação.
