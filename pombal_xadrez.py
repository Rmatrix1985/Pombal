#!/usr/bin/env python3
"""Mede o movimento dos pombos por uma câmara do pombal.

Zonas:
    xadrez — pombal 1 (pombal novo), câmara Tapo   → folha «Pombal - Xadrez»
    meio   — pombal 2 (pombal do meio), câmara eWeLink → folha «Pombal - Meio»

Corre no telemóvel Android antigo do pombal (Termux), na mesma rede Wi-Fi das câmaras.
Lê a imagem da câmara com o ffmpeg, compara cada imagem com a anterior e conta, em cada
zona da imagem, quantas vezes houve movimento. De hora a hora envia o resumo ao script
Google, que o guarda na folha da zona; a página pombal1-xadrez.html (?zona=meio para o
pombal do meio) desenha com esses dados o mapa de calor e as barras de movimento por hora.

Uso:
    python pombal_xadrez.py                     # xadrez, blocos de 1 hora
    python pombal_xadrez.py --zona meio         # pombal do meio, blocos de 1 hora
    python pombal_xadrez.py --zona meio --teste # blocos de 2 minutos, para confirmar que chega à folha
"""
from __future__ import annotations

import base64
import json
import logging
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

PASTA = Path(__file__).resolve().parent
FICHEIRO_CONFIG_COMEDOURO = PASTA / "config.json"      # do programa da zona de alimentação

# Imagem pequena e a cinzento: chega para ver movimento e é leve para um telemóvel antigo
LARGURA = 160
ALTURA = 90
TOTAL_PIXEIS = LARGURA * ALTURA
COLUNAS = 32
LINHAS = 18
LARGURA_CELULA = LARGURA // COLUNAS
ALTURA_CELULA = ALTURA // LINHAS
PIXEIS_POR_CELULA = LARGURA_CELULA * ALTURA_CELULA
QUADROS_POR_SEGUNDO = 2

LIMIAR_DIFERENCA = 25            # diferença mínima de brilho (0-255) para contar como movimento
FRACAO_MAXIMA_MUDANCA = 0.5      # se mais de metade da imagem muda, foi a luz (lâmpada, infravermelho)

MINUTOS_POR_BLOCO = 60
MINUTOS_POR_BLOCO_TESTE = 2
PAUSA_DEPOIS_DE_ERRO_SEGUNDOS = 30
TEMPO_LIMITE_PEDIDO_SEGUNDOS = 30
TEMPO_LIMITE_RTSP_MICROSSEGUNDOS = 15_000_000   # se a câmara ficar 15 s sem enviar nada, o ffmpeg desiste e volta a ligar
CARACTERES_ERRO_FFMPEG = 300

PORTA_RTSP = 554
FLUXO_PREDEFINIDO = "stream2"    # fluxo de baixa resolução da Tapo (configs antigas do xadrez não o guardam)
ESCALA_GRELHA = 1000             # cada zona: permilagem do tempo com movimento (0-1000)
DIGITOS_BASE36 = "0123456789abcdefghijklmnopqrstuvwxyz"
BASE_GRELHA = len(DIGITOS_BASE36)
PERCENTAGEM = 100
CASAS_DECIMAIS_ATIVIDADE = 3
MS_POR_SEGUNDO = 1000
PERMISSOES_SO_DONO = 0o600

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
registo = logging.getLogger("movimento")


# ── Zonas (uma câmara cada) ──────────────────────────────────
@dataclass(frozen=True)
class Zona:
    nome: str                 # vai no evento; o script escolhe a folha por este nome
    descricao: str
    marca_camara: str
    ajuda_conta: str
    utilizador_predefinido: str
    fluxo_predefinido: str

    @property
    def ficheiro_config(self) -> Path:
        return PASTA / f"config-{self.nome}.json"

    @property
    def ficheiro_pendentes(self) -> Path:
        return PASTA / f"{self.nome}-por-enviar.json"

    @property
    def ficheiro_erros_ffmpeg(self) -> Path:
        return PASTA / f"ffmpeg-{self.nome}.log"


ZONAS = {
    "xadrez": Zona("xadrez", "o xadrez (pombal novo)", "Tapo",
                   "Usa a «Conta da câmara» criada na app Tapo, não a conta da app.",
                   "", FLUXO_PREDEFINIDO),
    "meio": Zona("meio", "o pombal do meio", "eWeLink",
                 "Usa a «Conta RTSP» e a «Senha RTSP» da câmara na app eWeLink.",
                 "rtsp", "av_stream/ch0"),
}
ZONA_PREDEFINIDA = "xadrez"


# ── Configuração ─────────────────────────────────────────────
@dataclass(frozen=True)
class Configuracao:
    ip_camara: str
    utilizador: str
    palavra_passe: str
    url_script: str
    chave: str
    fluxo: str = FLUXO_PREDEFINIDO

    @property
    def url_rtsp(self) -> str:
        utilizador = urllib.parse.quote(self.utilizador, safe="")
        palavra_passe = urllib.parse.quote(self.palavra_passe, safe="")
        return f"rtsp://{utilizador}:{palavra_passe}@{self.ip_camara}:{PORTA_RTSP}/{self.fluxo}"


def ler_json(caminho: Path) -> dict | None:
    try:
        return json.loads(caminho.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except json.JSONDecodeError as erro:
        raise SystemExit(f"O ficheiro {caminho.name} tem um erro de formato: {erro}") from erro


def perguntar(texto: str, predefinido: str = "") -> str:
    sufixo = f" [{predefinido}]" if predefinido else ""
    resposta = input(f"{texto}{sufixo}: ").strip()
    return resposta or predefinido


def criar_configuracao(zona: Zona) -> Configuracao:
    """Primeira vez: pergunta os dados da câmara. O URL e a chave vêm do programa da alimentação."""
    print(f"Configuração da câmara de {zona.descricao} (só é pedida uma vez).")
    print(f"{zona.ajuda_conta}\n")
    comedouro = ler_json(FICHEIRO_CONFIG_COMEDOURO) or {}
    dados = {
        "ip_camara": perguntar(f"IP da câmara {zona.marca_camara}"),
        "utilizador": perguntar("Utilizador da conta da câmara", zona.utilizador_predefinido),
        "palavra_passe": perguntar("Palavra-passe da conta da câmara"),
        "url_script": comedouro.get("url_script") or perguntar("URL do script Google (termina em /exec)"),
        "chave": comedouro.get("chave") or perguntar("CHAVE_ALIMENTACAO"),
        "fluxo": perguntar("Caminho do vídeo na câmara", zona.fluxo_predefinido),
    }
    if comedouro.get("url_script"):
        print("Uso o mesmo URL do script e a mesma chave do programa da alimentação.")
    zona.ficheiro_config.write_text(json.dumps(dados, indent=2, ensure_ascii=False), encoding="utf-8")
    zona.ficheiro_config.chmod(PERMISSOES_SO_DONO)
    return Configuracao(**dados)


def carregar_configuracao(zona: Zona) -> Configuracao:
    ficheiro = zona.ficheiro_config
    dados = ler_json(ficheiro)
    if dados is None:
        if not sys.stdin.isatty():
            raise SystemExit(f"Falta o {ficheiro.name}: corre o programa uma vez à mão para o criar.")
        return criar_configuracao(zona)
    try:
        return Configuracao(**dados)
    except TypeError as erro:
        raise SystemExit(f"Faltam campos em {ficheiro.name}: {erro}") from erro


# ── Deteção de movimento ─────────────────────────────────────
def calcular_celula_de_cada_pixel() -> tuple[int, ...]:
    return tuple(
        (y // ALTURA_CELULA) * COLUNAS + (x // LARGURA_CELULA)
        for y in range(ALTURA)
        for x in range(LARGURA)
    )


CELULA_DO_PIXEL = calcular_celula_de_cada_pixel()


@dataclass
class Bloco:
    """Movimento acumulado num período (1 hora). Mutável de propósito: soma milhares de imagens."""
    inicio: datetime
    grelha: list[int] = field(default_factory=lambda: [0] * (COLUNAS * LINHAS))
    quadros: int = 0
    pixeis_em_movimento: int = 0
    ultimo_quadro: bytes = b""


def pixeis_alterados(atual: bytes, anterior: bytes) -> list[int]:
    return [indice for indice, (a, b) in enumerate(zip(atual, anterior)) if abs(a - b) > LIMIAR_DIFERENCA]


def acumular(bloco: Bloco, atual: bytes, anterior: bytes) -> None:
    bloco.ultimo_quadro = atual
    alterados = pixeis_alterados(atual, anterior)
    if len(alterados) > FRACAO_MAXIMA_MUDANCA * TOTAL_PIXEIS:
        return   # mudança de luz, não são pombos
    bloco.quadros += 1
    bloco.pixeis_em_movimento += len(alterados)
    for indice in alterados:
        bloco.grelha[CELULA_DO_PIXEL[indice]] += 1


def inicio_do_bloco(instante: datetime, minutos_por_bloco: int) -> datetime:
    minuto = instante.minute - instante.minute % minutos_por_bloco
    return instante.replace(minute=minuto, second=0, microsecond=0)


def em_base36(valor: int) -> str:
    return DIGITOS_BASE36[valor // BASE_GRELHA] + DIGITOS_BASE36[valor % BASE_GRELHA]


def codificar_grelha(bloco: Bloco) -> str:
    denominador = PIXEIS_POR_CELULA * bloco.quadros
    return "".join(
        em_base36(min(ESCALA_GRELHA, round(contagem / denominador * ESCALA_GRELHA)))
        for contagem in bloco.grelha
    )


def codificar_fundo(quadro: bytes) -> str | None:
    if len(quadro) != TOTAL_PIXEIS:
        return None
    return f"{LARGURA}x{ALTURA}:{base64.b64encode(quadro).decode('ascii')}"


def evento_do_bloco(zona: Zona, bloco: Bloco) -> dict[str, object]:
    atividade = bloco.pixeis_em_movimento / (TOTAL_PIXEIS * bloco.quadros) * PERCENTAGEM
    evento: dict[str, object] = {
        "evento": "xadrez",          # tipo de evento «movimento por câmara»; o nome ficou do primeiro
        "zona": zona.nome,
        "inicio": int(bloco.inicio.timestamp() * MS_POR_SEGUNDO),
        "quadros": bloco.quadros,
        "atividade": round(atividade, CASAS_DECIMAIS_ATIVIDADE),
        "colunas": COLUNAS,
        "linhas": LINHAS,
        "grelha": codificar_grelha(bloco),
    }
    fundo = codificar_fundo(bloco.ultimo_quadro)
    return {**evento, "fundo": fundo} if fundo else evento


# ── Envio para o script Google ───────────────────────────────
@dataclass
class Estado:
    zona: Zona
    bloco: Bloco
    pendentes: list[dict[str, object]]


def carregar_pendentes(zona: Zona) -> list[dict[str, object]]:
    try:
        dados = json.loads(zona.ficheiro_pendentes.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return []
    return dados if isinstance(dados, list) else []


def guardar_pendentes(estado: Estado) -> None:
    estado.zona.ficheiro_pendentes.write_text(json.dumps(estado.pendentes), encoding="utf-8")


def enviar_evento(config: Configuracao, evento: dict[str, object]) -> bool:
    """True se o evento ficou tratado (aceite ou recusado); False para tentar mais tarde."""
    corpo = json.dumps({**evento, "chave": config.chave}).encode("utf-8")
    pedido = urllib.request.Request(config.url_script, data=corpo, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(pedido, timeout=TEMPO_LIMITE_PEDIDO_SEGUNDOS) as resposta:
            resultado = json.loads(resposta.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as erro:
        registo.warning("Não consegui enviar (%s); fica guardado para depois.", erro)
        return False
    if not isinstance(resultado, dict) or not resultado.get("ok"):
        registo.warning("O script recusou o bloco: %s", resultado)
    return True


def enviar_pendentes(config: Configuracao, estado: Estado) -> None:
    if not estado.pendentes:
        return
    estado.pendentes = [evento for evento in estado.pendentes if not enviar_evento(config, evento)]
    guardar_pendentes(estado)


def fechar_bloco(estado: Estado) -> None:
    bloco = estado.bloco
    if bloco.quadros == 0:
        registo.info("Bloco das %s sem imagens válidas; não envio nada.", bloco.inicio.strftime("%H:%M"))
        return
    evento = evento_do_bloco(estado.zona, bloco)
    registo.info("[%s] Bloco das %s: %s imagens, %.2f %% de movimento.",
                 estado.zona.nome, bloco.inicio.strftime("%H:%M"), bloco.quadros, evento["atividade"])
    estado.pendentes = [*estado.pendentes, evento]
    guardar_pendentes(estado)


# ── Câmara (ffmpeg) ──────────────────────────────────────────
def comando_ffmpeg(url_rtsp: str) -> list[str]:
    filtro = f"fps={QUADROS_POR_SEGUNDO},scale={LARGURA}:{ALTURA},format=gray"
    return ["ffmpeg", "-nostdin", "-loglevel", "error", "-rtsp_transport", "tcp",
            "-timeout", str(TEMPO_LIMITE_RTSP_MICROSSEGUNDOS), "-i", url_rtsp,
            "-an", "-vf", filtro, "-f", "rawvideo", "-pix_fmt", "gray", "-"]


def ler_quadros(processo: subprocess.Popen) -> Iterator[bytes]:
    while True:
        quadro = processo.stdout.read(TOTAL_PIXEIS)
        if len(quadro) < TOTAL_PIXEIS:
            return
        yield quadro


def ultimo_erro_ffmpeg(zona: Zona) -> str:
    try:
        texto = zona.ficheiro_erros_ffmpeg.read_text(encoding="utf-8", errors="replace").strip()
    except FileNotFoundError:
        return ""
    return texto[-CARACTERES_ERRO_FFMPEG:]


def processar_quadros(config: Configuracao, quadros: Iterator[bytes], estado: Estado,
                      minutos_por_bloco: int, relogio: Callable[[], datetime] = datetime.now) -> None:
    anterior: bytes | None = None
    for atual in quadros:
        inicio_atual = inicio_do_bloco(relogio(), minutos_por_bloco)
        if inicio_atual != estado.bloco.inicio:
            fechar_bloco(estado)
            estado.bloco = Bloco(inicio_atual)
            enviar_pendentes(config, estado)
        if atual == anterior:
            continue   # cópia feita pelo ffmpeg quando a câmara falha o ritmo; contava como «sem movimento»
        if anterior is not None:
            acumular(estado.bloco, atual, anterior)
        anterior = atual


def ler_camara_ate_falhar(config: Configuracao, estado: Estado, minutos_por_bloco: int) -> None:
    with estado.zona.ficheiro_erros_ffmpeg.open("wb") as erros:
        processo = subprocess.Popen(comando_ffmpeg(config.url_rtsp), stdout=subprocess.PIPE, stderr=erros)
        try:
            processar_quadros(config, ler_quadros(processo), estado, minutos_por_bloco)
        finally:
            processo.kill()
            processo.wait()
    registo.warning("A câmara deixou de enviar imagem. %s", ultimo_erro_ffmpeg(estado.zona) or "Sem mensagem do ffmpeg.")


def vigiar(zona: Zona, config: Configuracao, minutos_por_bloco: int) -> None:
    estado = Estado(zona, Bloco(inicio_do_bloco(datetime.now(), minutos_por_bloco)), carregar_pendentes(zona))
    enviar_pendentes(config, estado)
    registo.info("A vigiar %s na câmara %s (blocos de %d min).", zona.descricao, config.ip_camara, minutos_por_bloco)
    try:
        while True:
            ler_camara_ate_falhar(config, estado, minutos_por_bloco)
            time.sleep(PAUSA_DEPOIS_DE_ERRO_SEGUNDOS)
    except KeyboardInterrupt:
        registo.info("A parar: envio o que já foi medido.")
        fechar_bloco(estado)
        enviar_pendentes(config, estado)


def escolher_zona(argumentos: list[str]) -> Zona:
    if "--zona" not in argumentos:
        return ZONAS[ZONA_PREDEFINIDA]
    posicao = argumentos.index("--zona") + 1
    nome = argumentos[posicao] if posicao < len(argumentos) else ""
    if nome not in ZONAS:
        raise SystemExit(f"Zona desconhecida: «{nome}». Escolhe uma de: {', '.join(ZONAS)}")
    return ZONAS[nome]


def main() -> None:
    if shutil.which("ffmpeg") is None:
        raise SystemExit("Falta o ffmpeg. No Termux escreve: pkg install ffmpeg")
    argumentos = sys.argv[1:]
    zona = escolher_zona(argumentos)
    minutos = MINUTOS_POR_BLOCO_TESTE if "--teste" in argumentos else MINUTOS_POR_BLOCO
    vigiar(zona, carregar_configuracao(zona), minutos)


if __name__ == "__main__":
    main()
