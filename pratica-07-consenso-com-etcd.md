# Prática 07: consenso com o etcd

**Disciplina:** Tópicos Especiais IV (Computação Distribuída)
**Curso:** Bacharelado em Sistemas de Informação, UNIPAM

A Prática 06 terminou com um problema sem solução completa. Sem quórum, a partição produziu dois
primários e uma reserva confirmada se perdeu. Com quórum, a escrita ficou protegida, mas a eleição
do valentão continuou escolhendo um primário em cada lado. O que falta é uma eleição que também
exija maioria, de modo que nunca existam dois líderes aceitando escritas ao mesmo tempo. É o que o
algoritmo Raft faz.

Esta prática não usa um programa escrito para a disciplina. Ela usa o **etcd**, um banco chave-valor
replicado com Raft, que é o serviço onde o Kubernetes guarda todo o estado de um cluster. Três nós do
etcd são distribuídos pelas duas máquinas virtuais, e a mesma vaga 12 das práticas anteriores passa a
ser uma chave do banco.

A prática tem quatro partes. Na primeira, o cluster é formado e o líder é identificado. Na segunda, o
líder cai e os outros dois elegem um novo, sem perder dados. Na terceira, dois nós caem e o nó que
sobra deixa de aceitar escritas. Na quarta, a rede entre as máquinas é cortada, e o lado com um nó só
para de escrever enquanto o lado com dois continua.

A prática não pede entrega. No fim de cada parte, um quadro destaca os **valores para analisar**,
que entram no relatório final da sequência de práticas, descrito na seção 7.

---

## Sumário

| Seção | Assunto |
|---|---|
| Quadro de referência | máquinas, nós, portas e comandos, para consulta rápida |
| 1 | Fundamentação |
| 2 | Preparação do ambiente |
| 3 | Primeira parte: o cluster e o líder |
| 4 | Segunda parte: a queda do líder |
| 5 | Terceira parte: a perda do quórum |
| 6 | Quarta parte: a partição de dois contra um |
| 7 | O relatório final |
| 8 | Síntese |
| 9 | Questões para estudo |
| 10 | Referência de comandos |
| 11 | Diagnóstico de falhas |
| 12 | Apêndice com o conteúdo integral do script |

---

## Objetivos de aprendizagem

Ao final desta prática o aluno deve ser capaz de:

- Formar um cluster etcd de três nós e identificar o líder, o mandato e o índice do log
- Explicar por que a queda do líder não interrompe o serviço por mais que alguns instantes
- Prever, pelo número de nós ativos, se uma escrita será aceita
- Distinguir a leitura linearizável da leitura serializável e explicar quando elas diferem
- Explicar por que, numa partição, só o lado com a maioria continua escrevendo
- Comparar o comportamento do etcd com o do valentão e da cópia primária das Práticas 05 e 06

---

## Quadro de referência

**As máquinas, as mesmas das práticas anteriores**

| Papel | Nome | Endereço na rede exclusiva de hospedeiro |
|---|---|---|
| nó `no2` | `banco` | 192.168.56.101 |
| nós `no1` e `no3` | `aplicacao` | 192.168.56.102 |

**Os nós e as portas**

| Nó | Máquina | Porta de clientes | Porta entre os nós |
|---|---|---|---|
| `no1` | `aplicacao` | 2379 | 2380 |
| `no2` | `banco` | 2379 | 2380 |
| `no3` | `aplicacao` | 22379 | 22380 |

A porta de clientes recebe os pedidos do `etcdctl`. A porta entre os nós transporta as mensagens do
Raft: pedidos de voto, entradas do log e as mensagens periódicas do líder. Como `no1` e `no3` estão
na mesma máquina, eles usam portas diferentes.

**O diretório de trabalho, nas duas máquinas**

```
/home/SEU_USUARIO/pratica07
```

**Os endereços de cliente dos três nós, usados pelo etcdctl**

```bash
export NOS=192.168.56.102:2379,192.168.56.101:2379,192.168.56.102:22379
```

**Os comandos do etcdctl usados na prática**

| Comando | Efeito |
|---|---|
| `./etcdctl --endpoints=$NOS member list -w table` | lista os membros do cluster |
| `./etcdctl --endpoints=$NOS endpoint status -w table` | mostra o líder, o mandato e o índice do log de cada nó |
| `./etcdctl --endpoints=$NOS put vaga12 Ana` | grava a chave `vaga12` com o valor `Ana` |
| `./etcdctl --endpoints=$NOS get vaga12` | lê a chave com leitura linearizável |
| `./etcdctl --endpoints=ENDERECO get vaga12 --consistency=s` | lê a cópia local de um nó, com leitura serializável |

---

## 1. Fundamentação

### 1.1 O que faltava na Prática 06

Na segunda parte da Prática 06, P5 e P4 foram primários ao mesmo tempo, um de cada lado da partição,
e cada um aceitou uma reserva diferente para a vaga 12. A causa estava na eleição. O valentão escolhe
o processo de maior número entre os que respondem, e cada lado da partição tinha o seu maior número.
O quórum de escrita protegeu os dados na terceira parte, mas não impediu que o lado menor elegesse um
primário que depois não conseguia gravar nada.

### 1.2 O Raft em quatro regras

O Raft resolve a eleição e a replicação com a mesma condição de maioria:

1. O tempo é dividido em **mandatos** numerados. Cada mensagem leva o número do mandato, e quem
   recebe um número maior que o seu passa a usá-lo e volta a ser seguidor.
2. Um seguidor que fica sem notícia do líder por um tempo limite sorteado vira **candidato**, abre um
   mandato novo e pede votos. Cada nó vota uma vez por mandato. Quem reúne a **maioria** dos votos é o
   **líder**.
3. O líder grava cada escrita no fim do seu **log** e a envia aos seguidores. Quando a maioria grava a
   entrada, ela está **efetivada**, e só então o cliente recebe a confirmação.
4. Um nó só vota em um candidato cujo log seja pelo menos tão atualizado quanto o seu. Por isso o novo
   líder sempre tem todas as entradas efetivadas.

Com três nós, a maioria é dois. Um nó pode cair sem que nada pare. Com dois nós fora, o que sobra
não consegue eleger um líder nem efetivar escritas.

### 1.3 Leitura linearizável e leitura serializável

O `etcdctl get` faz, por padrão, uma **leitura linearizável**: o nó consultado confirma com a maioria
que a sua cópia está atualizada antes de responder. Sem maioria, a leitura falha. Com a opção
`--consistency=s`, a leitura é **serializável**: o nó responde com a cópia local, sem consultar
ninguém. Ela funciona mesmo sem maioria, mas pode devolver um valor antigo. É a escolha entre
consistência e disponibilidade do teorema CAP, feita a cada leitura.

### 1.4 O tempo limite

O etcd usa, por padrão, uma mensagem periódica do líder a cada 100 ms e um tempo limite de eleição a
partir de 1000 ms. Uma nova eleição costuma terminar em um ou dois segundos depois da queda do líder.

---

## 2. Preparação do ambiente

As duas máquinas virtuais das práticas anteriores, ligadas. O etcd não precisa ser baixado da internet
durante a aula: o arquivo da versão 3.5.17 é distribuído junto com esta prática, na pasta `etcd/`, e
basta copiá-lo da máquina hospedeira para a máquina `banco`.

São necessários **cinco** terminais na máquina hospedeira: dois com acesso à máquina `banco` e três
com acesso à máquina `aplicacao`.

```bash
ssh SEU_USUARIO@192.168.56.101       # terminais de no2 e do cliente B
```

```bash
ssh SEU_USUARIO@192.168.56.102       # terminais de no1, no3 e do cliente A
```

### 2.1 Copiar o etcd para a máquina banco

O arquivo `etcd-v3.5.17-linux-amd64.tar.gz`, com cerca de 20 MB, está na pasta `etcd/` do pacote da
prática. Ele é o arquivo oficial publicado pelo projeto etcd no GitHub, sem nenhuma alteração.

Na máquina hospedeira, abrir o PowerShell na pasta onde o pacote foi extraído, entrar na pasta `etcd`
e copiar o arquivo para a máquina `banco`:

```bash
cd etcd
ssh SEU_USUARIO@192.168.56.101 "mkdir -p pratica07"
scp etcd-v3.5.17-linux-amd64.tar.gz SEU_USUARIO@192.168.56.101:~/pratica07/
```

Na máquina `banco`, conferir se o arquivo chegou inteiro:

```bash
cd ~/pratica07
sha256sum etcd-v3.5.17-linux-amd64.tar.gz
```

O resultado deve ser exatamente:

```
eff6ac621d41711085d0f38fab17d8fa3705f6326c3ff11301a1f5a71fc94edd  etcd-v3.5.17-linux-amd64.tar.gz
```

Esse valor é o que o projeto etcd publica para o arquivo, no `SHA256SUMS` da versão 3.5.17. Se for
diferente, a cópia foi interrompida, e o `scp` precisa ser repetido.

Em seguida, extrair os dois executáveis e conferir a versão:

```bash
tar xzf etcd-v3.5.17-linux-amd64.tar.gz
cp etcd-v3.5.17-linux-amd64/etcd etcd-v3.5.17-linux-amd64/etcdctl .
./etcd --version
```

A última linha deve mostrar `etcd Version: 3.5.17`. Os executáveis não precisam de instalação nem de
permissão de administrador.

**Caminho alternativo, com internet na máquina virtual.** Se o pacote não estiver disponível e a
máquina `banco` tiver acesso à internet pelo adaptador NAT, o mesmo arquivo pode ser baixado
diretamente nela, no lugar do `scp`, e conferido com o mesmo `sha256sum`:

```bash
mkdir -p ~/pratica07
cd ~/pratica07
wget https://github.com/etcd-io/etcd/releases/download/v3.5.17/etcd-v3.5.17-linux-amd64.tar.gz
```

### 2.2 O script de cada nó

Ainda na máquina `banco`, criar o arquivo `no.sh` com `nano -I no.sh`, colar o conteúdo do apêndice,
na seção 12, e torná-lo executável:

```bash
chmod +x no.sh
```

### 2.3 Copiar para a máquina aplicacao

Na máquina `banco`, criar o diretório na outra máquina e copiar os três arquivos:

```bash
ssh SEU_USUARIO@192.168.56.102 mkdir -p pratica07
scp etcd etcdctl no.sh SEU_USUARIO@192.168.56.102:~/pratica07/
```

Em todas as sessões, entrar no diretório e definir a variável com os endereços dos três nós:

```bash
cd ~/pratica07
export NOS=192.168.56.102:2379,192.168.56.101:2379,192.168.56.102:22379
```

**Atenção.** A variável `NOS` vale só para a sessão em que foi definida. Um terminal aberto depois
precisa do `export` de novo.

---

## 3. Primeira parte: o cluster e o líder

### 3.1 Iniciar os nós

| Passo | Terminal | Comando |
|---|---|---|
| 1 | no1, máquina `aplicacao` | `./no.sh no1` |
| 2 | no2, máquina `banco` | `./no.sh no2` |
| 3 | no3, máquina `aplicacao` | `./no.sh no3` |

Os três comandos devem ser digitados em sequência, sem demora entre eles. Um nó sozinho espera os
outros e não forma o cluster. Quando o terceiro sobe, os três se encontram, fazem a primeira eleição
e passam a responder. Os terminais dos nós ficam ocupados, e os comandos seguintes são digitados nos
terminais dos clientes.

### 3.2 Os membros

No terminal do cliente A:

```bash
./etcdctl --endpoints=$NOS member list -w table
```

A tabela tem três linhas, uma por nó, com o estado `started`, o nome, o endereço entre os nós e o
endereço de clientes. Os identificadores, em hexadecimal, variam de um cluster para outro.

### 3.3 O líder

```bash
./etcdctl --endpoints=$NOS endpoint status -w table
```

A tabela tem uma linha por nó. As colunas que interessam são três:

| Coluna | Significado |
|---|---|
| `IS LEADER` | `true` no líder e `false` nos seguidores |
| `RAFT TERM` | o mandato atual, igual nos três nós |
| `RAFT INDEX` | a posição da última entrada no log |

O líder pode ser qualquer um dos três. Ele é o primeiro nó que esgotou o tempo limite e reuniu dois
votos, e o sorteio do tempo limite muda o resultado a cada execução.

### 3.4 A primeira escrita

No cliente A:

```bash
./etcdctl --endpoints=$NOS put vaga12 Ana
```

A resposta é `OK`. No cliente B, na outra máquina:

```bash
./etcdctl --endpoints=$NOS get vaga12
```

A resposta tem duas linhas, a chave e o valor:

```
vaga12
Ana
```

Repetir o `endpoint status`. O `RAFT INDEX` aumentou nos três nós, porque a escrita virou uma entrada
do log, e a entrada foi copiada para todos.

**Valores para analisar**

| Item | Valor obtido |
|---|---|
| nó líder | o que estiver marcado com `true` |
| mandato depois da formação | o valor de `RAFT TERM` |
| `RAFT INDEX` antes e depois do `put` | os dois valores |
| leitura de `vaga12` no cliente B | Ana |

---

## 4. Segunda parte: a queda do líder

### 4.1 Derrubar o líder

| Passo | Terminal | Comando |
|---|---|---|
| 1 | o terminal do nó líder | `Ctrl+C`, que encerra o nó |
| 2 | cliente A | `./etcdctl --endpoints=$NOS endpoint status -w table` |

O nó encerrado não aparece na tabela, e uma mensagem avisa que não foi possível obter o estado
dele. Nos dois nós restantes, um deles é o novo líder, e o
`RAFT TERM` aumentou. Se o comando for digitado logo depois da queda, pode ser que nenhum dos dois
apareça como líder: é o intervalo da eleição. Basta repetir o comando depois de alguns segundos.

### 4.2 Escrever com dois de três

```bash
./etcdctl --endpoints=$NOS put vaga13 Bia
./etcdctl --endpoints=$NOS get vaga12
./etcdctl --endpoints=$NOS get vaga13
```

A escrita é aceita, porque dois nós formam a maioria de três. A reserva de Ana continua lá, porque o
novo líder tinha a entrada efetivada, como garante a quarta regra da seção 1.2.

### 4.3 A volta do antigo líder

No terminal do nó encerrado, iniciar o mesmo nó de novo, com o mesmo comando da seção 3.1. Ele
encontra o diretório `dados-noN` e volta ao cluster como seguidor. Em seguida, no cliente A, ler a
chave nova apenas na cópia local desse nó, trocando `ENDERECO` pelo endereço de clientes dele no
quadro de referência:

```bash
./etcdctl --endpoints=ENDERECO get vaga13 --consistency=s
./etcdctl --endpoints=$NOS endpoint status -w table
```

O nó que voltou já tem a reserva de Bia, que foi feita enquanto ele estava fora, e o mesmo
`RAFT INDEX` dos outros. Ele não retoma a liderança. Na Prática 05, o processo de maior número
tomava a liderança ao voltar. No Raft, o líder só muda quando um seguidor fica sem notícia dele.

**Valores para analisar**

| Item | Valor obtido |
|---|---|
| novo líder | o nó marcado com `true` depois da queda |
| mandato antes e depois da queda | os dois valores de `RAFT TERM` |
| `put vaga13 Bia` com dois nós | OK |
| `vaga12` depois da queda | Ana |
| `vaga13` no nó que voltou, leitura local | Bia |
| o nó que voltou assumiu a liderança? | não |

---

## 5. Terceira parte: a perda do quórum

### 5.1 Derrubar dois nós

Com os três nós ativos, encerrar dois deles com `Ctrl+C`, de modo que sobre um só. Qualquer par
serve. Em seguida, no cliente da máquina do nó que sobrou:

```bash
./etcdctl --endpoints=$NOS put vaga14 Caio
```

A escrita não é aceita. Depois de cinco segundos, o tempo limite do `etcdctl`, aparece:

```
Error: context deadline exceeded
```

O nó que sobrou está ativo, recebe o pedido e não consegue efetivá-lo, porque a entrada precisaria
estar em dois nós.

### 5.2 Ler sem maioria

Trocando `ENDERECO` pelo endereço de clientes do nó que sobrou:

```bash
./etcdctl --endpoints=ENDERECO get vaga12
./etcdctl --endpoints=ENDERECO get vaga12 --consistency=s
```

A primeira leitura, linearizável, falha pelo mesmo motivo da escrita. A segunda, serializável,
devolve Ana, a cópia local. O nó continua disponível para quem aceita um valor que pode estar
desatualizado.

### 5.3 Voltar a ter maioria

Iniciar de novo um dos nós encerrados e repetir o `put vaga14 Caio`. Com dois nós, a escrita volta a
ser aceita. Iniciar também o terceiro nó antes de seguir para a quarta parte.

**Valores para analisar**

| Item | Valor obtido |
|---|---|
| `put` com um nó de três | erro, `context deadline exceeded` |
| `get` linearizável com um nó | erro |
| `get` serializável com um nó | Ana |
| `put` depois de voltar a dois nós | OK |

---

## 6. Quarta parte: a partição de dois contra um

### 6.1 O corte

O nó `no2` está sozinho na máquina `banco`, e os nós `no1` e `no3` estão juntos na máquina
`aplicacao`. Bloquear o tráfego entre as duas máquinas produz uma partição de um contra dois, sem
encerrar nenhum nó.

Com os três nós ativos, no cliente B, na máquina `banco`:

```bash
sudo iptables -I INPUT -s 192.168.56.102 -j DROP
sudo iptables -I OUTPUT -d 192.168.56.102 -j DROP
```

As duas regras descartam tudo o que chega da máquina `aplicacao` e tudo o que vai para ela. As
sessões SSH continuam funcionando, porque vêm da máquina hospedeira, pelo endereço 192.168.56.1.

### 6.2 Os dois lados

Esperar alguns segundos. No cliente A, do lado com dois nós:

```bash
./etcdctl --endpoints=192.168.56.102:2379,192.168.56.102:22379 put vaga15 Davi
./etcdctl --endpoints=192.168.56.102:2379,192.168.56.102:22379 endpoint status -w table
```

A escrita é aceita. Se `no2` era o líder antes do corte, `no1` ou `no3` assumiu num mandato novo. No
cliente B, do lado com um nó:

```bash
./etcdctl --endpoints=192.168.56.101:2379 put vaga15 Eva
./etcdctl --endpoints=192.168.56.101:2379 get vaga15 --consistency=s
```

A escrita de Eva falha com `context deadline exceeded`. A leitura local não encontra a chave
`vaga15`, e nada é impresso, porque a reserva de Davi foi feita do outro lado do corte.

### 6.3 A rede volta

No cliente B, retirar as duas regras:

```bash
sudo iptables -D INPUT -s 192.168.56.102 -j DROP
sudo iptables -D OUTPUT -d 192.168.56.102 -j DROP
```

Esperar alguns segundos e repetir a leitura local em `no2`:

```bash
./etcdctl --endpoints=192.168.56.101:2379 get vaga15 --consistency=s
./etcdctl --endpoints=$NOS endpoint status -w table
```

Agora `no2` tem Davi. Ele recebeu do líder as entradas que perdeu, e os três nós voltam a ter o mesmo
`RAFT INDEX`. Não existe nenhuma reserva de Eva para reconciliar, porque ela nunca foi aceita.

### 6.4 O que comparar

Na terceira parte, os nós foram encerrados. Nesta, todos continuaram ativos, e a rede é que foi
dividida. Para o nó isolado, as duas situações são iguais: ele não recebe resposta da maioria e não
escreve. Na Prática 06, sem quórum, a mesma partição produziu duas reservas para a mesma vaga, e uma
delas se perdeu na sincronização.

**Valores para analisar**

| Item | Valor obtido |
|---|---|
| `put vaga15 Davi` do lado com dois nós | OK |
| `put vaga15 Eva` do lado com um nó | erro, `context deadline exceeded` |
| leitura local de `vaga15` em `no2` durante o corte | nada |
| leitura local de `vaga15` em `no2` depois do corte | Davi |
| reservas conflitantes para reconciliar | nenhuma |

---

## 7. O relatório final

Esta prática é a última etapa da sequência iniciada na Prática 04. Para o relatório final, ela é
executada de novo, e os quatro quadros de valores para analisar indicam o que deve ser obtido e
comparado. Nada é entregue agora.

As comparações que o relatório vai pedir partem destes quadros: a eleição do etcd contra a eleição
do valentão da Prática 05, e a partição com o etcd contra a partição sem quórum e com quórum da
Prática 06.

---

## 8. Síntese

| Pergunta | Valentão e cópia primária, Práticas 05 e 06 | Raft no etcd, Prática 07 |
|---|---|---|
| Quem vira líder | o maior número entre os que respondem | quem reúne a maioria dos votos |
| Dois líderes na partição | sim, um de cada lado | não, o lado menor não elege |
| O que volta a liderar quando o antigo líder retorna | o maior número toma a liderança | o líder atual continua |
| Quando uma escrita vale | conforme W, escolhido na linha de comando | sempre com a maioria |
| O que o lado menor faz na partição | sem quórum, aceita e diverge | recusa escritas e leituras linearizáveis |
| Escolha no teorema CAP | disponibilidade ou consistência, conforme W e R | consistência |

---

## 9. Questões para estudo

1. Na primeira parte, por que o líder pode ser um nó diferente a cada vez que o cluster é formado?
2. Na segunda parte, por que o `RAFT TERM` aumentou depois da queda do líder?
3. Por que o nó que voltou na seção 4.3 não retomou a liderança, ao contrário do que acontecia na
   Prática 05?
4. Com cinco nós, quantos podem cair sem que as escritas parem? E com quatro nós?
5. Na terceira parte, o nó que sobrou estava ativo. Por que ele não aceitou a escrita de Caio?
6. Qual leitura da seção 5.2 é consistente e qual é disponível, nos termos do teorema CAP?
7. Na quarta parte, se `no2` fosse o líder antes do corte, ele poderia continuar aceitando escritas
   sozinho? Por quê?
8. Comparar a quarta parte com a segunda parte da Prática 06: por que, no etcd, não há reserva perdida
   quando a rede volta?

---

## 10. Referência de comandos

**Iniciar um nó**

```bash
./no.sh no1          # maquina aplicacao
./no.sh no2          # maquina banco
./no.sh no3          # maquina aplicacao
```

**Consultar o cluster**

```bash
./etcdctl --endpoints=$NOS member list -w table
./etcdctl --endpoints=$NOS endpoint status -w table
```

**Escrever e ler**

```bash
./etcdctl --endpoints=$NOS put vaga12 Ana
./etcdctl --endpoints=$NOS get vaga12                       # linearizavel
./etcdctl --endpoints=ENDERECO get vaga12 --consistency=s   # serializavel, copia local
```

**Partição, na máquina banco**

```bash
sudo iptables -I INPUT -s 192.168.56.102 -j DROP            # corta
sudo iptables -I OUTPUT -d 192.168.56.102 -j DROP
sudo iptables -D INPUT -s 192.168.56.102 -j DROP            # desfaz
sudo iptables -D OUTPUT -d 192.168.56.102 -j DROP
```

**Recomeçar do zero**

Encerrar os três nós com `Ctrl+C` e apagar os diretórios de dados nas duas máquinas:

```bash
rm -rf dados-no1 dados-no2 dados-no3
```

---

## 11. Diagnóstico de falhas

| Sintoma | Causa provável | Verificação |
|---|---|---|
| `scp: No such file or directory` | o PowerShell não está na pasta `etcd` do pacote | entrar na pasta com `cd` e repetir o `scp` |
| o `sha256sum` mostra outro valor | a cópia do arquivo foi interrompida | apagar o arquivo na máquina `banco` e repetir o `scp` |
| `wget: unable to resolve host address` | no caminho alternativo, a máquina virtual está sem internet | usar o arquivo do pacote, copiado com `scp` |
| `bind: address already in use` | o nó já está em execução em outro terminal | encerrar a outra instância, conferindo com `ss -ltnp` |
| `bind: cannot assign requested address` | o nó foi iniciado na máquina errada | `no2` na máquina `banco`, `no1` e `no3` na máquina `aplicacao` |
| o primeiro nó fica parado e não responde | os outros dois ainda não foram iniciados | iniciar os três em sequência |
| `member ... has already been bootstrapped` | o diretório de dados de um nó foi apagado, mas os outros dois ainda o conhecem | recomeçar do zero nas duas máquinas, conforme a seção 10 |
| `context deadline exceeded` com os três nós ativos | as regras do `iptables` ficaram ativas | `sudo iptables -L -n` na máquina `banco` e retirar as regras |
| `etcdctl` responde `Error: ... connection refused` | a variável `NOS` não foi definida nesta sessão | repetir o `export NOS=...` |

---

## 12. Apêndice com o conteúdo integral do script

### 12.1 `no.sh`, nas máquinas `banco` e `aplicacao`

```bash
#!/bin/bash
# Inicia um no do cluster etcd da Pratica 07.
# no1 e no3 na maquina aplicacao, no2 na maquina banco.
# Uso: ./no.sh no1   (ou no2, ou no3)

BANCO=192.168.56.101
APLICACAO=192.168.56.102
CLUSTER="no1=http://$APLICACAO:2380,no2=http://$BANCO:2380,no3=http://$APLICACAO:22380"

case "$1" in
  no1) IP=$APLICACAO; CLIENTE=2379;  PARES=2380 ;;
  no2) IP=$BANCO;     CLIENTE=2379;  PARES=2380 ;;
  no3) IP=$APLICACAO; CLIENTE=22379; PARES=22380 ;;
  *)   echo "Uso: ./no.sh no1 | no2 | no3"; exit 1 ;;
esac

# A porta CLIENTE recebe os pedidos do etcdctl. A porta PARES liga os nos entre si, pelo Raft.
# Na primeira execucao o no cria o diretorio dados-noN. Nas seguintes, volta ao cluster com os dados guardados.
exec ./etcd --name "$1" --data-dir "dados-$1" \
  --listen-client-urls "http://$IP:$CLIENTE" --advertise-client-urls "http://$IP:$CLIENTE" \
  --listen-peer-urls "http://$IP:$PARES" --initial-advertise-peer-urls "http://$IP:$PARES" \
  --initial-cluster "$CLUSTER" --initial-cluster-token pratica07 --initial-cluster-state new \
  --log-level warn
```

---

## Referência bibliográfica

ETCD AUTHORS. **etcd documentation, version 3.5**. Disponível em: https://etcd.io/docs/v3.5/.
Acesso em: 17 nov. 2026.

KLEPPMANN, Martin. **Designing Data-Intensive Applications**. Sebastopol: O'Reilly, 2017.
Capítulo 9, consistência e consenso.

ONGARO, Diego; OUSTERHOUT, John. In search of an understandable consensus algorithm. In: USENIX
ANNUAL TECHNICAL CONFERENCE, 2014, Philadelphia. **Proceedings** [...]. Berkeley: USENIX, 2014.
p. 305-319.

VAN STEEN, Maarten; TANENBAUM, Andrew S. **Distributed Systems**. 4. ed. 2023. Capítulo 8,
tolerância a falhas.
