#!/usr/bin/env python3
"""Vigilante do telemóvel do pombal.

- De minuto a minuto confirma que os programas das câmaras e o acesso remoto (sshd) estão a
  correr; se algum parou (o Android às vezes fecha-os), volta a arrancá-lo.
- De 10 em 10 minutos manda um «sinal de vida» ao script Google com o estado de tudo:
  programas, reinícios, dados à espera de envio e bateria. Se o sinal deixar de chegar,
  o script manda um email de alarme.

Os dados das câmaras nunca se perdem por falta de internet: cada programa guarda-os numa
fila no telemóvel e envia-os quando a ligação volta. Este vigilante só garante que os
programas estão vivos e que o dono fica a saber quando não estão.

Uso:  python vigia_pombal.py
"""
from __future__ import annotations

import json
import logging
import socket
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

PASTA = Path(__file__).resolve().parent
FICHEIRO_CONFIG = PASTA / "config.json"           # do programa da alimentação (URL e chave)
COMANDO_BATERIA = ("termux-battery-status",)     # precisa da app Termux:API e do pacote termux-api
TEMPO_LIMITE_BATERIA_SEGUNDOS = 15
TOMADA_DESLIGADA = "UNPLUGGED"

SEGUNDOS_ENTRE_VERIFICACOES = 60
VERIFICACOES_ENTRE_SINAIS = 10                     # sinal de vida de 10 em 10 minutos
TEMPO_LIMITE_PEDIDO_SEGUNDOS = 20
EVENTO_SINAL = "sinal"

# Câmaras na rede local: se nenhuma responder durante uns minutos, o telemóvel ficou numa
# banda/antena do Wi-Fi que não as vê (aconteceu a 09/12). Desligar e ligar o Wi-Fi resolve.
FICHEIROS_CONFIG_CAMARAS = {"xadrez": "config-xadrez.json", "meio": "config-meio.json"}
PORTA_RTSP = 554
TEMPO_LIMITE_CAMARA_SEGUNDOS = 3
VERIFICACOES_SEM_CAMARAS_PARA_RELIGAR = 5          # 5 minutos sem ver nenhuma câmara
VERIFICACOES_MINIMAS_ENTRE_RELIGACOES = 30         # no máximo uma vez a cada 30 minutos
SEGUNDOS_WIFI_DESLIGADO = 8
COMANDO_WIFI = "termux-wifi-enable"
TEMPO_LIMITE_WIFI_SEGUNDOS = 15

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
registo = logging.getLogger("vigia")


@dataclass(frozen=True)
class Programa:
    nome: str
    argumentos: tuple[str, ...]
    padrao: str                                    # como reconhecer o processo (pgrep -f)
    ficheiro_registo: str
    ficheiro_pendentes: str

    @property
    def comando(self) -> list[str]:
        return ["python", *self.argumentos]


PROGRAMAS = (
    Programa("alimentacao", ("pombal_alimentacao.py",), r"pombal_alimentacao\.py",
             "pombal.log", "eventos-por-enviar.json"),
    Programa("xadrez", ("pombal_xadrez.py",), r"pombal_xadrez\.py$",
             "xadrez.log", "xadrez-por-enviar.json"),
    Programa("meio", ("pombal_xadrez.py", "--zona", "meio"), r"pombal_xadrez\.py --zona meio",
             "meio.log", "meio-por-enviar.json"),
)


def esta_a_correr(padrao: str) -> bool:
    resultado = subprocess.run(["pgrep", "-f", padrao], capture_output=True, check=False)
    return resultado.returncode == 0


def arrancar(programa: Programa) -> None:
    with (PASTA / programa.ficheiro_registo).open("ab") as destino:
        subprocess.Popen(programa.comando, cwd=PASTA, stdout=destino, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    registo.warning("O programa %s estava parado; voltei a arrancá-lo.", programa.nome)


def garantir_sshd() -> None:
    if esta_a_correr(r"sshd"):
        return
    subprocess.run(["sshd"], check=False)
    registo.warning("O acesso remoto (sshd) estava parado; voltei a arrancá-lo.")


def contar_pendentes(nome_ficheiro: str) -> int:
    try:
        dados = json.loads((PASTA / nome_ficheiro).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return 0
    return len(dados) if isinstance(dados, list) else 0


def ler_bateria() -> dict[str, object]:
    try:
        resultado = subprocess.run(COMANDO_BATERIA, capture_output=True, text=True,
                                   timeout=TEMPO_LIMITE_BATERIA_SEGUNDOS, check=True)
        dados = json.loads(resultado.stdout)
        nivel = int(dados["percentage"])
        tomada = str(dados["plugged"])
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, KeyError, TypeError, ValueError) as erro:
        registo.warning("Não consegui ler a bateria: %s", erro)
        return {}
    return {"bateria": nivel, "a_carregar": tomada != TOMADA_DESLIGADA}


def ler_ips_camaras() -> dict[str, str]:
    ips: dict[str, str] = {}
    for nome, ficheiro in FICHEIROS_CONFIG_CAMARAS.items():
        try:
            ips[nome] = str(json.loads((PASTA / ficheiro).read_text(encoding="utf-8"))["ip_camara"])
        except (FileNotFoundError, json.JSONDecodeError, KeyError) as erro:
            registo.warning("Sem IP da câmara %s em %s: %s", nome, ficheiro, erro)
    return ips


def camara_visivel(ip: str) -> bool:
    try:
        with socket.create_connection((ip, PORTA_RTSP), timeout=TEMPO_LIMITE_CAMARA_SEGUNDOS):
            return True
    except OSError:
        return False


def ver_camaras(ips: dict[str, str]) -> dict[str, bool]:
    return {nome: camara_visivel(ip) for nome, ip in ips.items()}


def mudar_wifi(ligado: bool) -> None:
    estado = "true" if ligado else "false"
    try:
        subprocess.run([COMANDO_WIFI, estado], capture_output=True, timeout=TEMPO_LIMITE_WIFI_SEGUNDOS, check=False)
    except (OSError, subprocess.SubprocessError) as erro:
        registo.warning("Não consegui pôr o Wi-Fi em %s: %s", estado, erro)


def religar_wifi() -> None:
    registo.warning("Há %d minutos que não vejo nenhuma câmara; vou desligar e ligar o Wi-Fi.",
                    VERIFICACOES_SEM_CAMARAS_PARA_RELIGAR)
    mudar_wifi(False)
    time.sleep(SEGUNDOS_WIFI_DESLIGADO)
    mudar_wifi(True)                                # termina sempre com o Wi-Fi ligado


def deve_religar_wifi(verificacoes_sem_camaras: int, verificacoes_desde_religacao: int) -> bool:
    return (verificacoes_sem_camaras >= VERIFICACOES_SEM_CAMARAS_PARA_RELIGAR
            and verificacoes_desde_religacao >= VERIFICACOES_MINIMAS_ENTRE_RELIGACOES)


def carregar_ligacao_script() -> tuple[str, str]:
    try:
        dados = json.loads(FICHEIRO_CONFIG.read_text(encoding="utf-8"))
        return dados["url_script"], dados["chave"]
    except (FileNotFoundError, json.JSONDecodeError, KeyError) as erro:
        raise SystemExit(f"Não consegui ler o URL e a chave de {FICHEIRO_CONFIG.name}: {erro}") from erro


def montar_sinal(reinicios: dict[str, int], camaras: dict[str, bool]) -> dict[str, object]:
    return {
        "evento": EVENTO_SINAL,
        "camaras": dict(camaras),
        "programas": {p.nome: esta_a_correr(p.padrao) for p in PROGRAMAS},
        "reinicios": dict(reinicios),
        "pendentes": {p.nome: contar_pendentes(p.ficheiro_pendentes) for p in PROGRAMAS},
        **ler_bateria(),
    }


def enviar_sinal(url_script: str, chave: str, sinal: dict[str, object]) -> None:
    corpo = json.dumps({**sinal, "chave": chave}).encode("utf-8")
    pedido = urllib.request.Request(url_script, data=corpo, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(pedido, timeout=TEMPO_LIMITE_PEDIDO_SEGUNDOS) as resposta:
            resultado = json.loads(resposta.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as erro:
        registo.warning("Sem internet para o sinal de vida (%s). Os dados continuam guardados na fila.", erro)
        return
    if not isinstance(resultado, dict) or not resultado.get("ok"):
        registo.warning("O script recusou o sinal de vida: %s", resultado)


def verificar_programas(reinicios: dict[str, int]) -> dict[str, int]:
    garantir_sshd()
    parados = [p for p in PROGRAMAS if not esta_a_correr(p.padrao)]
    for programa in parados:
        arrancar(programa)
    return {**reinicios, **{p.nome: reinicios.get(p.nome, 0) + 1 for p in parados}}


def vigiar() -> None:
    url_script, chave = carregar_ligacao_script()
    ips_camaras = ler_ips_camaras()
    reinicios: dict[str, int] = {}
    verificacao = 0
    sem_camaras = 0
    desde_religacao = VERIFICACOES_MINIMAS_ENTRE_RELIGACOES
    registo.info("Vigilante ligado: confirmo os programas a cada %d s.", SEGUNDOS_ENTRE_VERIFICACOES)
    while True:
        reinicios = verificar_programas(reinicios)
        camaras = ver_camaras(ips_camaras)
        sem_camaras = 0 if not camaras or any(camaras.values()) else sem_camaras + 1
        desde_religacao += 1
        if deve_religar_wifi(sem_camaras, desde_religacao):
            religar_wifi()
            sem_camaras, desde_religacao = 0, 0
        if verificacao % VERIFICACOES_ENTRE_SINAIS == 0:
            enviar_sinal(url_script, chave, montar_sinal(reinicios, camaras))
        verificacao += 1
        time.sleep(SEGUNDOS_ENTRE_VERIFICACOES)


if __name__ == "__main__":
    vigiar()
