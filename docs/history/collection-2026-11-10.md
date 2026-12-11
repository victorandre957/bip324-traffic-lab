# Coleta acelerada e teste de portas — 2026-11-10

Todos os comandos usam diretamente `scripts/run_training_captures.py`, a entrada
padrão do lab. Não há lançador adicional.
Ocultação/shaping fica para outra campanha. O perfil de ritmo mainnet permanece
como teste separado: preservou o sinal de identificação, mas alterou os resultados
das classes de atividade.

Todos os comandos partem de `fellowship`. Antes de uma nova sessão, inicie o
cluster existente e confirme o acesso, usando seu `.venv`:

```bash
source .venv/bin/activate
minikube start
kubectl cluster-info --request-timeout=10s
```

A coleta precisa de Docker/Minikube ativos. Se `minikube start` falhar, resolva
esse erro antes de iniciar o batch. Não é necessário apagar o cluster.

Se o Docker falhar ao criar `veth` com `operation not supported`, confira:

```bash
uname -r
ls /usr/lib/modules
modprobe -n -v veth
```

Se faltam os módulos da versão em execução após uma atualização do kernel,
reinicie o PC para carregar um kernel instalado com os módulos correspondentes.
Apagar o Minikube não corrige a ausência desses módulos.
Referência: [ArchWiki — problemas após atualização de kernel](https://wiki.archlinux.org/title/General_troubleshooting#Cannot_use_some_peripherals_after_kernel_upgrade).

## 1. Mais dados de treinamento

```bash
python bip324-traffic-lab/scripts/run_training_captures.py 10 \
  --duration 60 --seed-prefix ml-fast-v1 \
  --noise-profile background-heavy --block-profile mixed \
  --timing-profile accelerated --coverage-profile \
  --bitcoin-image bip324-traffic-lab-bitcoin:31.99.0-baseline \
  --p2p-port-mode fixed --dataset-purpose training \
  --max-wall-minutes 0 \
  --output-dir bip324-traffic-lab/results-training-fast-v1
```

São dez capturas sequenciais de 60 minutos de medição, além de startup/coleta.
O perfil `accelerated` sorteia blocos com média de 17 segundos. `mixed` alterna
cargas pequena, média e mainnet-like. O ruído é background-heavy desde o início.
`--coverage-profile` inclui sincronização de nós atrasados durante a medição para
obter blocos completos, além do relay normal. Esse é um cenário controlado de
cobertura; não representa a frequência de sincronização na mainnet.

Saída: `results-training-fast-v1`, seeds `ml-fast-v1-001` a `010`.
O mesmo comando pula capturas aceitas e compatíveis. O número é o total desejado,
não a quantidade adicional. Pode usar um total maior depois. Ctrl+C pede parada
graciosa; repita para retomar. Há somente uma captura ativa por vez.

## 2. Compilar a imagem de portas uma vez

```bash
python bip324-traffic-lab/scripts/build_bitcoin_image.py \
  --ref ff2d7effb9513f7c13dea5398792f35072d492c6 \
  --tag bip324-traffic-lab-bitcoin:31.99.0-randomize-ff2d7eff --jobs 4

minikube image load bip324-traffic-lab-bitcoin:31.99.0-randomize-ff2d7eff
```

O commit congelado da branch `feat/implement-randomize-ports` é
`ff2d7effb9513f7c13dea5398792f35072d492c6`. Seu pai é exatamente a baseline
`b2c45888fde06429e86913fab5e7b7a075f091c3`; wallet e cifra são os mesmos.
O helper compila via `git archive`, sem trocar checkout e sem incluir mudanças
não commitadas. Compile uma vez, carregue no Minikube e preserve a imagem
durante toda a comparação.

## 3. Validação pareada de portas

Controle com portas fixas:

```bash
python bip324-traffic-lab/scripts/run_training_captures.py 3 \
  --duration 20 --seed-prefix ports-fast-v1 \
  --noise-profile background-heavy --block-profile mixed \
  --timing-profile accelerated --coverage-profile \
  --bitcoin-image bip324-traffic-lab-bitcoin:31.99.0-randomize-ff2d7eff \
  --p2p-port-mode fixed --dataset-purpose validation-only \
  --max-wall-minutes 0 \
  --output-dir bip324-traffic-lab/results-validation/ports-fast-v1/fixed
```

Portas aleatórias, com a mesma imagem e seeds:

```bash
python bip324-traffic-lab/scripts/run_training_captures.py 3 \
  --duration 20 --seed-prefix ports-fast-v1 \
  --noise-profile background-heavy --block-profile mixed \
  --timing-profile accelerated --coverage-profile \
  --bitcoin-image bip324-traffic-lab-bitcoin:31.99.0-randomize-ff2d7eff \
  --p2p-port-mode randomized --dataset-purpose validation-only \
  --max-wall-minutes 0 \
  --output-dir bip324-traffic-lab/results-validation/ports-fast-v1/randomized
```

Cada comando completa até três capturas de 20 minutos em sequência e pula as
já aceitas. Para intercalar os pares, use `1 --start-index 1` em ambos, depois
`1 --start-index 2` e `1 --start-index 3`, mantendo os demais argumentos.

Os seis casos usam a mesma imagem da branch, seeds, ruído, carga, cobertura e
ritmo acelerado. Só `port=18444`/`port=0` muda. Seeds iguais repetem escolhas
configuradas, não chaves, pacotes ou instantes idênticos. A branch escolhe a
porta de escuta no startup e a persiste; não troca a porta continuamente.
O runner verifica a porta real no settings.json e faz conexões ao endpoint real.

Saídas separadas: `results-validation/ports-fast-v1/fixed` e `randomized`.
Todos são `validation-only`: avaliar os modelos
congelados, sem treinar ou escolher limiares com esses casos. Portas não são
entradas dos modelos; mudanças de desempenho precisam ser interpretadas junto
com variabilidade, efeitos indiretos e suporte de cada classe.

## Preparo posterior, no projeto de ML

Treino:

```bash
python -m bip324_traffic_ml prepare-accepted \
  --lab-root bip324-traffic-lab/results-training-fast-v1 \
  --seed-prefix ml-fast-v1 \
  --features-root bip324-traffic-ml/artifacts/features \
  --output-dir bip324-traffic-ml/data
```

Para os controles e portas aleatórias, execute o preparo uma vez por subpasta
(`fixed`, depois `randomized`), usando sempre o **mesmo** output-dir
`bip324-traffic-ml/data-validation/ports-fast-v1` e features-root
`bip324-traffic-ml/artifacts/features-validation/ports-fast-v1`.
Isso cria IDs únicos mesmo com seeds iguais nos pares. O resumo preserva
`source_seed`, `p2p_port_mode` e `dataset_purpose` para juntar cada par depois.
Os datasets de validação ficam fora de `data/`; o treino também rejeita os casos
marcados como validation-only/randomized se não estiverem explicitamente no teste.
