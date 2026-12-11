# Execução em sessões de até uma hora

Para a coleta atual, use o comando do [README](../README.md) e o
[perfil de atividade variável](variable-activity.md). As receitas de campanhas
anteriores ficam em [history/](history/); não representam o layout atual do código.

Todos os comandos abaixo partem da pasta `fellowship`. O limite de uma hora é
aplicado aos batches de coleta, incluindo preparação, medição e encerramento;
instalação inicial/downloads/compilação são etapas separadas.

## 1. Preparar o ambiente uma vez

Para a VM dedicada somente à coleta, use Linux x86_64 com Docker Engine,
kubectl, Helm e Minikube com driver Docker. O menor porte que vale testar é
4 vCPU, 12 GiB de RAM e 100 GiB de SSD para 100 capturas de 60 minutos,
sem extração ou treino na mesma VM; configure Minikube com 4 vCPU e 8 GiB.
Quatro capturas recentes ocuparam aproximadamente 0,5 GiB cada, portanto
100 capturas exigem cerca de 50 GiB só para os artefatos de coleta. Os 100 GiB
reservam espaço para sistema, imagens, cache do Docker e tentativas falhas.
Esse piso ainda precisa de validação em VM. A VM precisa permitir
containers privilegiados, `hostPID` e `NET_ADMIN` para o sniffer e o controle de
latência. Reserve mais memória e disco se também for executar análise e treino
na VM. A análise gerou aproximadamente 1,3 GiB de intermediários por captura;
se eles também forem mantidos para 100 capturas na VM, solicite ao menos
250 GiB de SSD ou execute análise e treino em outra máquina.

Use um único `.venv` na raiz do workspace. Python 3.12 satisfaz os requisitos
declarados pelo lab, Warnet, análise e ML. Se o ambiente já tem `warnet --help`
funcionando, não é necessário reinstalar. Em uma VM nova:

```bash
cd ~/fellowship
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -e warnet
source .venv/bin/activate
warnet --help
```

Instale Docker, Minikube, kubectl e Helm para a distribuição Linux da VM.
Verifique Docker antes de compilar as imagens:

```bash
docker info
```

Use um cluster dedicado, com um único node. A captura lê a bridge inteira; não
execute outras experiências simultâneas. O runner também rejeita pods antigos
`tank-*`, `noise-generator*` e `isp-sniffer*` em qualquer namespace e usa um lock
no cluster. Não usa mais o namespace `default` para os pods da simulação.

## 2. Compilar imagens a partir dos commits exatos

Não use `bitcoin/build/bin` antigo: a versão desses binários não corresponde ao
checkout. O helper abaixo usa `git archive` e compila dentro do Docker, sem
checkout, reset, alteração de branch ou inclusão de mudanças não commitadas.

Baseline usado na captura aceita `ml-v2-001`, fixado pelo commit completo:

```bash
python bip324-traffic-lab/scripts/build_bitcoin_image.py \
  --ref b2c45888fde06429e86913fab5e7b7a075f091c3 \
  --tag bip324-traffic-lab-bitcoin:31.99.0-baseline --jobs 4

bip324-traffic-lab/scripts/build_noise_image.sh

minikube start --driver=docker --cpus=4 --memory=8192
kubectl cluster-info
kubectl config current-context

minikube image load bip324-traffic-lab-bitcoin:31.99.0-baseline
minikube image load bip324-traffic-lab-torrent:2.0.11
```

O binário `bitcoind` da captura aceita tem SHA-256
`663fa20b868dfac71ea3a28a7f6167612a37bf3dc80780d47fa431ddda9d7dc3`.
Confira esse hash na VM depois do build; não misture binários diferentes na mesma
campanha. O build grava o commit, o SHA-256 do arquivo de fontes e a tag em
`/usr/local/share/bip324-build.json` dentro da imagem.

O runner verifica as imagens locais nos nós antes de criar a rede. Imagens presentes
somente no Docker do host não bastam: o `minikube image load` é necessário.
Se aparecer `ImagePullBackOff` para `bip324-traffic-lab-*`, não é falta de CPU: o
Kubernetes tentou buscar uma imagem local que não foi carregada. Use os comandos
acima no mesmo perfil Minikube do kube-context da coleta.

A autoridade Tor privada usa votação inicial e recorrente de 60 segundos; o
cliente começa com diretório de estado novo. O paralelismo interno usa `NumCPUs 1`;
a autoridade e os relays têm limite de 768 MiB e `MaxMemInQueues 256 Mbytes`,
evita-se assim depender da contagem de CPUs do host para tarefas de compressão.
A medição aguarda transferências
úteis de todos os geradores, dentro de um timeout de preparação. Esses parâmetros
são específicos da rede de teste, conforme as [opções de Tor privado](https://spec.torproject.org/proposals/135-private-tor-networks.html).

O primeiro uso também pode baixar as imagens de Python, Tor e netshoot. Isso
consome tempo de preparação, sem contar como captura útil. Se a preparação
esgotar o limite do batch, a execução será reprovada e deve ser repetida.

## 3. Fazer primeiro uma captura curta de aceitação

```bash
python bip324-traffic-lab/scripts/run_training_captures.py 1 \
  --duration 2 --seed-prefix smoke-v2 \
  --block-profile small --dataset-purpose diagnostic \
  --output-dir bip324-traffic-lab/results-diagnostic \
  --max-wall-minutes 60
```

Só iniciar o conjunto de treinamento depois que essa captura terminar com
`status: finished` em `metadata.json` e `accepted: true` em `capture-quality.json`.
O sniffer desativa GRO/GSO/TSO na bridge e nas interfaces dos pods da execução,
antes de iniciar o tcpdump. Ele usa acesso privilegiado e `hostPID` para alcançar
os namespaces de rede desses pods; não capture em um cluster compartilhado.

Se Tor, perda de pacotes, cópia ou offloads falharem, não ignorar o erro para
completar a coleta. Uma captura curta valida execução, não realismo estatístico.

## 4. Coletar as 20 seeds em vários dias

```bash
source .venv/bin/activate

python bip324-traffic-lab/scripts/run_training_captures.py 20 \
  --duration 20 --seed-prefix ml-v2 \
  --noise-profile background-heavy --block-profile mixed \
  --timing-profile accelerated \
  --max-wall-minutes 60 \
  --output-dir bip324-traffic-lab/results-training-v2
```

**Repita exatamente o mesmo comando em cada sessão.** O alvo é o intervalo
`ml-v2-001` a `ml-v2-020`; as seeds já aceitas são puladas automaticamente.
O número `20` é o total de posições nesse intervalo, incluindo as já concluídas.
`--start-index` muda o início do intervalo, mas não é necessário para a retomada
normal. Essa semântica substitui a do script antigo.

Cada sessão só começa outra captura se ainda houver `20 + 10` minutos disponíveis
(medição mais reserva estimada). Assim, pode concluir uma ou duas capturas por
sessão; não há promessa de duas, pois depende do startup. Os 20 runs totalizam
6h40 de medição, distribuídas em várias sessões, além dos preparativos.

O limite total é de 60 minutos. Há 90 segundos reservados dentro desse limite
para interrupção graciosa e coleta. Se faltar tempo, o subprocesso recebe SIGINT;
se não encerrar na reserva, recebe SIGKILL. Um run incompleto não é aceito. A
estimativa de dez minutos não é uma garantia de startup; o limite continua valendo.

O código e a configuração são identificados por hash. Seeds aceitas com outra
configuração causam erro em vez de misturar experimentos. Se alterar parâmetros
ou código durante a campanha, use um prefixo e diretório novos. Não reconstrua a
mesma tag com fontes diferentes no meio do dataset; registre os image IDs e compare
o manifesto de build e o hash do `bitcoind` entre máquinas. Reserve `ml-v2-017` a
`ml-v2-020` para teste final, sem usá-las para
ajustar features, hiperparâmetros ou limiares.

Se a coleta continuar em outra máquina, transfira os diretórios de código com
suas alterações locais, inclusive `bitcoin/.git`, e o diretório completo da seed
aceita `ml-v2-001`. A seed `ml-v2-002` incompleta não conta; o batch a repetirá.
Compare `source_signature()` entre as máquinas antes de usar o mesmo prefixo e
diretório de resultados; o valor muda sempre que o código do lab muda. Uma cópia
feita apenas de clones remotos pode perder alterações locais do lab.

O ruído fica ativo desde o início da medição. A captura não filtra Bitcoin nem
portas: inclui todo o tráfego observado na bridge. Todas as famílias precisam
comprovar tráfego útil. Os 120 blocos de preparação, funding e sincronização dos
nós ficam antes da captura, para reduzir padrões artificiais de startup.

### Lote contínuo na VM: 100 capturas de 60 minutos

```bash
python bip324-traffic-lab/scripts/run_training_captures.py 100 \
  --duration 60 --seed-prefix ml-vm-v2 \
  --noise-profile background-heavy --block-profile mixed \
  --timing-profile accelerated \
  --bitcoin-image bip324-traffic-lab-bitcoin:31.99.0-baseline \
  --p2p-port-mode fixed --dataset-purpose training \
  --max-wall-minutes 0 \
  --output-dir bip324-traffic-lab/results-training-vm-v2
```

`--max-wall-minutes 0` remove apenas o limite da sessão: cada captura mede 60
minutos, passa pela validação e então a próxima seed começa automaticamente. O
processo termina quando as 100 seeds são aceitas. Se uma seed falhar, o lote para
com erro para inspeção; repetir o mesmo comando retoma da primeira seed ainda não
aceita. Preparação e coleta acrescentam tempo além dos 60 minutos de medição por
seed. Use código e imagens idênticos durante toda a campanha.

### Coleta com ritmo de mainnet e reserva de UTXOs

O erro `too many unconfirmed transactions in cluster` vem da mempool do Core:
trocos não confirmados estavam formando cadeias durante a espera por blocos.
O gerador usa agora entradas confirmadas e prepara a reserva de UTXOs antes
da captura, inclusive para o minerador. O intervalo exponencial dos blocos
continua com média de 600 segundos, sem máximo e sem mineração de recuperação.
Não é necessário reconstruir ou recarregar a imagem Bitcoin para essa correção.

Interrompa o lote antigo com Ctrl+C antes de reiniciar. O processo já em execução
continua com o código antigo; mudanças nas fontes também reprovam a assinatura
da coleta em andamento. Use prefixo e diretório novos para a versão corrigida:

```bash
source .venv/bin/activate
python bip324-traffic-lab/scripts/run_training_captures.py 10 \
  --duration 60 --seed-prefix ml-mainnet-v2 \
  --noise-profile background-heavy --block-profile mainnet-like \
  --timing-profile mainnet \
  --bitcoin-image bip324-traffic-lab-bitcoin:31.99.0-baseline \
  --p2p-port-mode fixed --dataset-purpose training \
  --max-wall-minutes 0 \
  --output-dir bip324-traffic-lab/results-training-mainnet-v2
```

Cada captura mede 60 minutos, além da preparação e coleta de artefatos. Confira
`bitcoin_transaction_workload` no `metadata.json`: tentativas, sucessos e falhas
por emissor/carga. Mais de 10% de falhas em qualquer emissor/carga reprova o run.
Capturas anteriores não são alteradas; runs antigos com rejeições frequentes de
transações precisam ser auditados antes de servir de referência de realismo.

Se a imagem baseline retornar `Internal bug detected: Fee needed > fee paid`,
o gerador trata o caso exato de RPC -4 com uma única nova tentativa, descontando
a taxa entre os destinatários. O bug foi reproduzido com 252 destinatários:
o troco faz o total chegar a 253 saídas, mudando o tamanho do contador CompactSize.
A quantidade de saídas e seus destinos são preservados; os valores recebidos
ficam um pouco menores. As recuperações ficam em
`bitcoin_transaction_workload.fee_shortfall_recoveries_by_node` no metadata.
Não é necessário recompilar o Core. Se só há seeds falhas no diretório, repita
o mesmo comando: elas não contam como concluídas. Se já existem seeds aceitas
com outra assinatura de código, use um novo prefixo/diretório.

Regressão opcional curta, usando somente a imagem já
instalada, um container descartável sem rede externa e nenhuma captura:

```bash
cd bip324-traffic-lab
BIP324_TEST_BITCOIN_IMAGE=bip324-traffic-lab-bitcoin:31.99.0-baseline \
  ../.venv/bin/python -m unittest tests.test_wallet_rpc_integration
```

Em notebook, execute o lote dentro de `systemd-inhibit --what=sleep:idle:handle-lid-switch
--mode=block --why="Captura BIP324 em andamento"` para impedir suspensão enquanto
o processo estiver ativo. Uma suspensão no meio da medição deixa uma lacuna no
PCAP e pode fazer clientes de ruído parecerem inativos; a captura deve ser
rejeitada e repetida com a mesma seed. O inibidor é liberado quando o lote termina.

Para uma nova campanha de treino que inclua exemplos de sincronização de blocos
completos, use um prefixo e diretório novos e acrescente `--coverage-profile`.
Nesse perfil, nós atrasados entram após o início da captura e sincronizam blocos
via V2. O churn também usa apenas V2. Essa entrada tardia é um cenário de
cobertura controlada; compare seus resultados com capturas normais para avaliar
o quanto o modelo depende do padrão de sincronização. Verifique as contagens de
`block` no preparo antes de considerar a classe coberta. Capturas da campanha
antiga não podem ser retomadas com o código novo sob o mesmo prefixo, pois a
assinatura da simulação mudou.
Nas quatro primeiras capturas de cobertura, o perfil `mainnet-like` produziu
blocos de mediana aproximada de 37 kB e máximo de 500 kB. O nome do perfil
descreve a carga configurada, não uma equivalência medida com a mainnet.

## 5. Validação da branch de portas aleatórias

Construa uma segunda imagem, sem mudar o checkout:

```bash
python bip324-traffic-lab/scripts/build_bitcoin_image.py \
  --ref feat/implement-randomize-ports \
  --tag bip324-traffic-lab-bitcoin:31.99.0-randomize --jobs 4

minikube image load bip324-traffic-lab-bitcoin:31.99.0-randomize
```

O recurso dessa branch é ativado com **`port=0`**. Ela escolhe uma porta no
primeiro startup e persiste a escolha, não troca portas continuamente. O runner
lê `settings.json`, conecta diretamente ao IP/porta real e rejeita o caso se os
quatro nós com listener não estiverem em portas da faixa 49152–65534. `tank-0005`
é outbound-only e não precisa de porta de escuta aleatória.

Execute o controle em uma sessão:

```bash
python bip324-traffic-lab/scripts/run_training_captures.py 1 \
  --duration 20 --seed-prefix ports-pair \
  --block-profile medium --timing-profile accelerated \
  --bitcoin-image bip324-traffic-lab-bitcoin:31.99.0-randomize \
  --p2p-port-mode fixed --dataset-purpose validation-only \
  --output-dir bip324-traffic-lab/results-validation/ports-fixed \
  --max-wall-minutes 60
```

Execute a intervenção em outra sessão:

```bash
python bip324-traffic-lab/scripts/run_training_captures.py 1 \
  --duration 20 --seed-prefix ports-pair \
  --block-profile medium --timing-profile accelerated \
  --bitcoin-image bip324-traffic-lab-bitcoin:31.99.0-randomize \
  --p2p-port-mode randomized --dataset-purpose validation-only \
  --output-dir bip324-traffic-lab/results-validation/ports-randomized \
  --max-wall-minutes 60
```

Mesma imagem, seed, duração, ruído e carga; só muda a configuração da porta.
A seed igual reproduz escolhas configuradas, não os mesmos pacotes, chaves ou
instantes do sistema. Preserve ambos exclusivamente para avaliação. Para mais
pares, use `3` em vez de `1` em ambos os comandos e repita-os em outras sessões.

**Interpretação correta:** o ML atual exclui portas como features. Portanto, a
mudança de portas sozinha não deveria necessariamente derrubá-lo. Uma queda pode
indicar efeitos indiretos, variabilidade ou dependência indevida no pipeline.
O comparador heurístico limitado à porta 18444 vai perder esses fluxos por
construção; isso não é um erro do XGBoost. Na análise posterior, usar o escopo
`all-flows`; não avaliar somente o CSV de `bitcoin-port`. Não retreinar nem
selecionar limiares com esses casos. A CLI de ML atual ainda não possui um comando
para avaliar novos CSVs com um modelo congelado; essa etapa precisa ser adicionada
quando as capturas estiverem disponíveis, sem invocar `train` sobre a validação.

## 6. Validação separada do realismo temporal

Um run de 40 minutos por sessão, com média de dez minutos entre blocos:

```bash
python bip324-traffic-lab/scripts/run_training_captures.py 3 \
  --duration 40 --seed-prefix realism-v2 \
  --block-profile mainnet-like --timing-profile mainnet \
  --dataset-purpose validation-only \
  --output-dir bip324-traffic-lab/results-validation/realism \
  --max-wall-minutes 60
```

Repetir o comando em outras sessões até completar as três seeds. Os intervalos
são exponenciais, portanto o número de blocos varia; não se força um bloco no
início ou final só para alcançar uma cota. Esse perfil também diminui a frequência
do churn e prolonga as sessões transitórias. Não é uma reprodução da distribuição
real de tamanhos de blocos/transações: medir os resultados em `block-events.jsonl`.

## 7. Desligamento, interrupções e backups

Espere o processo terminar antes de desligar. Ao voltar, inicie o Minikube se
necessário, ative a venv e repita o comando do batch. `Ctrl+C` pede encerramento
gracioso; perda de energia ou SIGKILL podem deixar namespace/lock pendentes.

Inspecione antes de remover qualquer recurso:

```bash
kubectl -n default get configmap bip324-traffic-lab-lock -o yaml
kubectl get pods --all-namespaces
```

Se confirmou que não há coleta ativa e o namespace indicado é de uma execução
interrompida, remova **somente aquele namespace** e o lock:

```bash
kubectl delete namespace NAMESPACE_DA_EXECUCAO_INTERROMPIDA
kubectl -n default delete configmap bip324-traffic-lab-lock
```

Não apagar `results-*`: eles contêm os dados e a informação de retomada. Fazer
backup dos PCAPs, logs, metadados e imagens usadas; os diretórios de resultados
não são versionados no Git. Capturas malsucedidas permanecem para diagnóstico.

## Limites e verificação desta alteração

Testes unitários e de regressão, transferências HTTP/TLS reais em localhost,
parsing SOCKS fragmentado, compilação Python e Helm lint/render foram executados.
A rede completa Kubernetes/Tor/Bitcoin e o build C++ das imagens ainda precisam
passar pela captura curta de aceitação. Não foram gerados novos dados científicos.

O laboratório continua com cinco nós regtest, um kernel compartilhado, poucos
servidores e seis famílias de ruído: HTTP, HTTPS, Tor privado, BitTorrent real,
UDP sintético e obfs4-shaped (não um protocolo obfs4 completo). QUIC/HTTP3, redes
residenciais/NAT reais, diversidade de sistemas operacionais e replay de uma
carga mainnet medida não estão implementados. O dump global dá mais visibilidade
que a de um ISP típico; resultados positivos demonstram um sinal neste cenário,
não capacidade de identificar qualquer tráfego Bitcoin na Internet.
