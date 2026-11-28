import json
import re
import socket
import sys
import threading
import time

# Os processos da pratica: P2 e P4 na maquina banco, P1, P3 e P5 na maquina aplicacao.
PROCESSOS = {
    "P1": ("192.168.56.102", 9501),
    "P2": ("192.168.56.101", 9502),
    "P3": ("192.168.56.102", 9503),
    "P4": ("192.168.56.101", 9504),
    "P5": ("192.168.56.102", 9505),
}
TEMPO_LIMITE = 2.0


def numero(nome):
    return int(nome[1:])


def versao_txt(v):
    return "(%d, P%d)" % (v[0], v[1])


class Processo:
    def __init__(self, nome, grupo, w, r):
        self.nome = nome
        self.grupo = ["P%d" % i for i in range(1, grupo + 1)]
        self.outros = [p for p in self.grupo if p != nome]
        self.w = w
        self.r = r
        self.relogio = 0
        self.trava = threading.RLock()
        self.enviadas = {}
        # Particao simulada: processos com que este processo deixou de se comunicar, sem saber
        self.cortados = set()
        # Replicacao: cada vaga guarda o cliente e a versao (relogio de Lamport, numero do processo)
        self.reservas = {}
        self.pendentes = {}
        self.confirmacoes = set()
        self.respostas = {}
        self.esperando = None
        # Eleicao pelo algoritmo do valentao, como na Pratica 05
        self.lider = self.grupo[-1]
        self.em_eleicao = False
        self.recebeu_resposta = False
        self.pong = False
        self.registro = open(nome + ".log", "w")
        self.soquete = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.soquete.bind(("0.0.0.0", PROCESSOS[nome][1]))

    def anotar(self, texto):
        linha = "L=%d %s %s" % (self.relogio, self.nome, texto)
        print(linha)
        self.registro.write(linha + "\n")
        self.registro.flush()

    # O relogio de Lamport da Pratica 04, com o ajuste no recebimento.
    def avancar(self):
        self.relogio += 1

    def local(self, texto="evento local"):
        with self.trava:
            self.avancar()
            self.anotar(texto)

    def enviar(self, destinos, tipo, texto, extra=None):
        with self.trava:
            self.avancar()
            mensagem = {"de": self.nome, "relogio": self.relogio, "tipo": tipo}
            mensagem.update(extra or {})
            dados = json.dumps(mensagem).encode("utf-8")
            for destino in destinos:
                self.enviadas[tipo] = self.enviadas.get(tipo, 0) + 1
                # Na particao, a mensagem sai normalmente e se perde no caminho.
                if destino in self.cortados:
                    continue
                try:
                    self.soquete.sendto(dados, PROCESSOS[destino])
                except OSError:
                    pass
            self.anotar("%s para %s" % (texto, ", ".join(destinos)))

    def receber(self, m):
        with self.trava:
            self.avancar()
            if self.relogio <= m["relogio"]:
                self.relogio = m["relogio"] + 1
            print()
            self.anotar("recebe %s de %s (mensagem com %d)" % (m["tipo"], m["de"], m["relogio"]))
            tratar = getattr(self, "ao_receber_" + m["tipo"].lower())
            tratar(m)
            print("%s> " % self.nome, end="", flush=True)

    def escutar(self):
        while True:
            try:
                dados, _ = self.soquete.recvfrom(65536)
            except OSError:
                continue
            m = json.loads(dados.decode("utf-8"))
            with self.trava:
                perdida = m["de"] in self.cortados
            if not perdida:
                self.receber(m)

    def ao_receber_msg(self, m):
        pass

    # Particao silenciosa: o processo continua enviando, mas nada atravessa o corte.
    def particao(self, lado):
        with self.trava:
            if self.nome in lado:
                self.cortados = set(p for p in self.grupo if p not in lado)
            else:
                self.cortados = set(p for p in self.grupo if p in lado)
            lado_a = sorted(set(self.grupo) - self.cortados, key=numero)
            print("Particao: este lado tem %s. Nenhuma mensagem chega a %s, nem vem de la."
                  % (" ".join(lado_a), " ".join(sorted(self.cortados, key=numero))))

    def unir(self):
        with self.trava:
            self.cortados = set()
            print("A rede voltou a ligar todos os processos.")

    # Espera as respostas de todos os outros processos, ou o tempo limite.
    def aguardar(self, conjunto):
        fim = time.time() + TEMPO_LIMITE
        while time.time() < fim:
            with self.trava:
                if len(conjunto) == len(self.outros):
                    return
            time.sleep(0.02)

    # Copia primaria: so o primario aceita a reserva e a repassa as replicas.
    def reservar(self, vaga, cliente):
        with self.trava:
            if self.lider != self.nome:
                print("Este processo nao e o primario. O primario e %s." % self.lider)
                return
            if vaga in self.reservas:
                print("  vaga %s ja reservada para %s, pedido recusado" % (vaga, self.reservas[vaga][0]))
                return
            # A versao e o par do proprio envio da ESCRITA: relogio de Lamport e numero do processo.
            self.confirmacoes = set()
            versao = (self.relogio + 1, numero(self.nome))
            self.esperando = versao
            self.enviar(self.outros, "ESCRITA", "envia ESCRITA vaga %s %s versao %s"
                        % (vaga, cliente, versao_txt(versao)),
                        {"vaga": vaga, "cliente": cliente, "versao": list(versao)})
        self.aguardar(self.confirmacoes)
        with self.trava:
            self.esperando = None
            total = len(self.confirmacoes) + 1
            print("  confirmacoes: %d de %d, contando o primario. Quorum de escrita: %d"
                  % (total, len(self.grupo), self.w))
            if total < self.w:
                self.local("escrita recusada: vaga %s %s, sem quorum" % (vaga, cliente))
                print("%s> " % self.nome, end="", flush=True)
                return
            self.reservas[vaga] = (cliente, versao)
            self.local("efetiva a reserva da vaga %s para %s" % (vaga, cliente))
            self.enviar(self.outros, "EFETIVA", "envia EFETIVA versao %s" % versao_txt(versao),
                        {"versao": list(versao)})
            print("%s> " % self.nome, end="", flush=True)

    def ao_receber_escrita(self, m):
        versao = tuple(m["versao"])
        self.pendentes[versao] = (m["vaga"], m["cliente"])
        self.enviar([m["de"]], "CONFIRMA", "confirma versao %s" % versao_txt(versao),
                    {"versao": list(versao)})

    def ao_receber_confirma(self, m):
        if self.esperando == tuple(m["versao"]):
            self.confirmacoes.add(m["de"])

    def ao_receber_efetiva(self, m):
        versao = tuple(m["versao"])
        if versao in self.pendentes:
            vaga, cliente = self.pendentes.pop(versao)
            self.aplicar(vaga, cliente, versao)

    def aplicar(self, vaga, cliente, versao):
        atual = self.reservas.get(vaga)
        if atual is None or versao > atual[1]:
            if atual is not None:
                print("  vaga %s: %s %s substituida por %s %s"
                      % (vaga, atual[0], versao_txt(atual[1]), cliente, versao_txt(versao)))
            self.reservas[vaga] = (cliente, versao)
            print("  vaga %s reservada para %s, versao %s" % (vaga, cliente, versao_txt(versao)))

    # Leitura com quorum R: com R = 1, cada processo responde com o que tem.
    def ler(self, vaga):
        with self.trava:
            proprio = self.reservas.get(vaga)
            if self.r <= 1:
                self.mostrar_vaga(vaga, proprio, "copia local")
                return
            self.respostas = {self.nome: proprio}
            self.enviar(self.outros, "LEITURA", "envia LEITURA vaga %s" % vaga, {"vaga": vaga})
        self.aguardar_leitura()
        with self.trava:
            total = len(self.respostas)
            print("  respostas: %d de %d, contando este processo. Quorum de leitura: %d"
                  % (total, len(self.grupo), self.r))
            if total < self.r:
                print("  leitura recusada: sem quorum")
                return
            valores = [v for v in self.respostas.values() if v is not None]
            maior = max(valores, key=lambda v: v[1]) if valores else None
            self.mostrar_vaga(vaga, maior, "maior versao entre %d copias" % total)

    def aguardar_leitura(self):
        fim = time.time() + TEMPO_LIMITE
        while time.time() < fim:
            with self.trava:
                if len(self.respostas) == len(self.grupo):
                    return
            time.sleep(0.02)

    def mostrar_vaga(self, vaga, valor, origem):
        if valor is None:
            print("  vaga %s: livre (%s)" % (vaga, origem))
        else:
            print("  vaga %s: %s, versao %s (%s)" % (vaga, valor[0], versao_txt(valor[1]), origem))

    def ao_receber_leitura(self, m):
        valor = self.reservas.get(m["vaga"])
        extra = {"vaga": m["vaga"], "valor": None if valor is None else [valor[0], list(valor[1])]}
        self.enviar([m["de"]], "VALOR", "responde VALOR vaga %s" % m["vaga"], extra)

    def ao_receber_valor(self, m):
        v = m["valor"]
        self.respostas[m["de"]] = None if v is None else (v[0], tuple(v[1]))

    # Sincronizacao depois da particao: vence a maior versao de cada vaga.
    def estado(self):
        return {vaga: [c, list(v)] for vaga, (c, v) in self.reservas.items()}

    def sincronizar(self):
        with self.trava:
            self.respostas = {self.nome: None}
            self.enviar(self.outros, "SINCRONIA", "pede o ESTADO", {"reservas": self.estado()})
        self.aguardar_leitura()
        with self.trava:
            print("  estados recebidos: %d" % (len(self.respostas) - 1))
            self.enviar(self.outros, "ESTADO", "envia o ESTADO combinado", {"reservas": self.estado()})
            print("%s> " % self.nome, end="", flush=True)

    def combinar(self, reservas):
        for vaga, (cliente, versao) in reservas.items():
            self.aplicar(vaga, cliente, tuple(versao))

    def ao_receber_sincronia(self, m):
        self.combinar(m["reservas"])
        self.enviar([m["de"]], "ESTADO", "responde ESTADO", {"reservas": self.estado()})

    def ao_receber_estado(self, m):
        self.combinar(m["reservas"])
        if m["de"] not in self.respostas:
            self.respostas[m["de"]] = None

    # Eleicao pelo algoritmo do valentao, igual a da Pratica 05.
    def verificar(self):
        with self.trava:
            lider = self.lider
            if lider == self.nome:
                print("Este processo e o lider.")
                return
            self.pong = False
            self.enviar([lider], "PING", "envia PING ao lider")
        time.sleep(TEMPO_LIMITE)
        with self.trava:
            respondeu = self.pong
        if respondeu:
            print("  o lider %s respondeu" % lider)
        else:
            print("  o lider %s nao respondeu em %g s" % (lider, TEMPO_LIMITE))
            self.iniciar_eleicao()

    def ao_receber_ping(self, m):
        self.enviar([m["de"]], "PONG", "responde PONG")

    def ao_receber_pong(self, m):
        self.pong = True

    def iniciar_eleicao(self):
        with self.trava:
            if self.em_eleicao:
                return
            self.em_eleicao = True
            self.recebeu_resposta = False
            maiores = [p for p in self.grupo if numero(p) > numero(self.nome)]
            if maiores:
                self.enviar(maiores, "ELEICAO", "envia ELEICAO")
        if maiores:
            threading.Thread(target=self.aguardar_respostas, daemon=True).start()
        else:
            self.assumir()

    def aguardar_respostas(self):
        time.sleep(TEMPO_LIMITE)
        with self.trava:
            if not self.recebeu_resposta:
                print("\n  nenhum processo maior respondeu em %g s" % TEMPO_LIMITE)
        if not self.recebeu_resposta:
            self.assumir()
            return
        print("\n  um processo maior respondeu, %s sai da disputa e espera o COORDENADOR" % self.nome)
        time.sleep(3 * TEMPO_LIMITE)
        with self.trava:
            sem_anuncio = self.em_eleicao
            self.em_eleicao = False
        if sem_anuncio:
            print("\n  nenhum COORDENADOR chegou, nova eleicao")
            self.iniciar_eleicao()

    def assumir(self):
        with self.trava:
            self.lider = self.nome
            self.em_eleicao = False
            menores = [p for p in self.grupo if numero(p) < numero(self.nome)]
            if menores:
                self.enviar(menores, "COORDENADOR", "anuncia COORDENADOR")
            print("  %s e o novo lider e o primario" % self.nome)
            print("%s> " % self.nome, end="", flush=True)

    def ao_receber_eleicao(self, m):
        self.enviar([m["de"]], "RESPOSTA", "responde OK a ELEICAO")
        threading.Thread(target=self.iniciar_eleicao, daemon=True).start()

    def ao_receber_resposta(self, m):
        self.recebeu_resposta = True

    def ao_receber_coordenador(self, m):
        self.lider = m["de"]
        self.em_eleicao = False
        print("  novo lider e primario: %s" % m["de"])


AJUDA = ("Comandos: reservar VAGA CLIENTE | ler VAGA | reservas | particao P.. | unir | sincronizar |\n"
         "          verificar | eleicao | lider | contagem | relogio | sair")


def cmd_processo(args):
    nome = args[0].upper()
    if nome not in PROCESSOS:
        print("Processo desconhecido. Use P1 a P5.")
        sys.exit(1)
    grupo = int(args[args.index("--grupo") + 1]) if "--grupo" in args else 5
    w = int(args[args.index("--w") + 1]) if "--w" in args else 1
    r = int(args[args.index("--r") + 1]) if "--r" in args else 1
    if numero(nome) > grupo:
        print("O processo %s nao faz parte de um grupo de %d processos." % (nome, grupo))
        sys.exit(1)
    p = Processo(nome, grupo, w, r)
    print("Processo %s, porta UDP %d, grupo %s, primario inicial %s."
          % (nome, PROCESSOS[nome][1], " ".join(p.grupo), p.lider))
    print("Quorum de escrita W = %d, quorum de leitura R = %d, N = %d." % (w, r, grupo))
    print(AJUDA)
    print("L=0 %s inicio" % nome)
    threading.Thread(target=p.escutar, daemon=True).start()
    while True:
        try:
            partes = input("%s> " % nome).split()
        except EOFError:
            break
        if not partes:
            continue
        if partes[0] == "reservar" and len(partes) == 3:
            p.reservar(partes[1], partes[2])
        elif partes[0] == "ler" and len(partes) == 2:
            p.ler(partes[1])
        elif partes[0] == "reservas":
            with p.trava:
                if not p.reservas:
                    print("Nenhuma reserva.")
                for vaga, (cliente, versao) in sorted(p.reservas.items()):
                    print("  vaga %s: %s, versao %s" % (vaga, cliente, versao_txt(versao)))
        elif partes[0] == "particao" and len(partes) >= 2:
            lado = set(x.upper() for x in partes[1:])
            if not lado <= set(p.grupo):
                print("Use nomes do grupo: %s" % " ".join(p.grupo))
            else:
                p.particao(lado)
        elif partes[0] == "unir":
            p.unir()
        elif partes[0] == "sincronizar":
            p.sincronizar()
        elif partes[0] == "verificar":
            p.verificar()
        elif partes[0] == "eleicao":
            p.iniciar_eleicao()
        elif partes[0] == "lider":
            print("Lider e primario: %s" % p.lider)
        elif partes[0] == "contagem":
            with p.trava:
                total = sum(p.enviadas.values())
                print("Mensagens enviadas por %s: %s, total %d" % (p.nome, ", ".join(
                    "%s %d" % (t, n) for t, n in sorted(p.enviadas.items())) or "nenhuma", total))
        elif partes[0] == "relogio":
            print("L=%d" % p.relogio)
        elif partes[0] == "sair":
            break
        else:
            print(AJUDA)


# Ordem total: pelo valor do relogio e, no empate, pelo numero do processo.
def cmd_ordenar(arquivos):
    eventos = []
    for arquivo in arquivos:
        with open(arquivo) as f:
            for linha in f:
                m = re.match(r"L=(\d+) (P\d) (.*)", linha.strip())
                if m:
                    eventos.append((int(m.group(1)), int(m.group(2)[1:]), m.group(2), m.group(3)))
    eventos.sort()
    for n, (valor, _, processo, texto) in enumerate(eventos, 1):
        print("%3d  L=%-4d %s %s" % (n, valor, processo, texto))


if __name__ == "__main__":
    if "--mesma-maquina" in sys.argv:
        PROCESSOS = {nome: ("127.0.0.1", porta) for nome, (_, porta) in PROCESSOS.items()}
    # No laboratorio tecnico, cada lado roda num computador, com o endereco dado na linha de comando.
    for opcao, nomes in (("--banco", ("P2", "P4")), ("--aplicacao", ("P1", "P3", "P5"))):
        if opcao in sys.argv:
            ip = sys.argv[sys.argv.index(opcao) + 1]
            for n in nomes:
                PROCESSOS[n] = (ip, PROCESSOS[n][1])
    if len(sys.argv) >= 3 and sys.argv[1] == "processo":
        cmd_processo(sys.argv[2:])
    elif len(sys.argv) >= 3 and sys.argv[1] == "ordenar":
        cmd_ordenar(sys.argv[2:])
    else:
        print("Uso: python3 replicas.py processo P1..P5 [--grupo N] [--w W] [--r R] [--mesma-maquina]")
        print("                                       [--banco IP] [--aplicacao IP]")
        print("     python3 replicas.py ordenar P1.log P2.log P3.log P4.log P5.log")
        sys.exit(1)
