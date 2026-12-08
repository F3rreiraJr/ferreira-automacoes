#!/usr/bin/env python3
"""
Bot do Telegram da Ferreira Telecom: você manda um comando (ou o nome do agente) e ele responde com o relatório.
Usa só a biblioteca padrão do Python 3.9+. Responde SOMENTE ao seu usuário do Telegram.

Variáveis de ambiente (ficam em /etc/relatorio-sgp.env, junto com as outras):
    TELEGRAM_TOKEN     token que o @BotFather entregou ao criar o bot
    TELEGRAM_USER_ID   número do seu usuário no Telegram (se estiver vazio, o bot só responde qual é o seu número)
    (mais as variáveis do SGP e do Chatmix, que os relatórios usam)
Opcionais: DIR_APP (padrão /opt/relatorio-sgp), BOT_SAIDA_DIR (padrão RELATORIO_DIR/bot), TELEGRAM_API_URL (testes)

Comandos (com ou sem a barra):  caixa | auditor | operacao | gestao | despacho | cobranca | sentinela | ajuda
    perguntas livres: "quanto recebemos esta semana?", "quantas OS abertas?", "quantos contratos?"
    caixa dia 20 | caixa amanhã | caixa 15/12 | caixa sexta | caixa 2026-11-20   contas a pagar de outro dia
    caixa semana          resumo dos próximos 7 dias
    gestao semanal        resumo dos últimos 7 dias
Áudio: mande um áudio curto dizendo o agente; a transcrição roda na própria VM (faster-whisper).
Os relatórios são gerados no modo "sem envio": o texto volta aqui no Telegram e nada vai para o WhatsApp.
"""
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import unicodedata
import urllib.request
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Fortaleza")
API = os.environ.get("TELEGRAM_API_URL", "https://api.telegram.org").rstrip("/")
TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
DONO = os.environ.get("TELEGRAM_USER_ID", "").strip()
DIR_APP = os.environ.get("DIR_APP", "/opt/relatorio-sgp")
PY = sys.executable or "/usr/bin/python3"
LIMITE_TELEGRAM = 3800  # o Telegram aceita 4096 caracteres por mensagem
LEADS_DIR = os.environ.get("LEADS_DIR", "/var/lib/relatorio-sgp/leads")      # planilhas do SGP (só nesta VM, só o dono)
COLETA_DIR = os.environ.get("COLETA_DIR", "/var/lib/relatorio-sgp/coleta15")  # coleta do Chatmix
FEEDBACK_ARQ = "auditoria_feedback.jsonl"
EXT_TABELA = (".csv", ".xlsx", ".tsv", ".txt")

# nome -> (script, descrição, tempo máximo em segundos, aceita data AAAA-MM-DD, opção extra aceita)
AGENTES = {
    "caixa":    ("contas_a_pagar_dia.py", "contas a pagar de hoje e atrasadas", 180, True, "semana"),
    "auditor":  ("auditoria_chatmix.py", "atendimentos do Chatmix de ontem", 900, True, None),
    "operacao": ("painel_operacao.py", "OS, técnicos, agenda e contratos", 300, True, None),
    "gestao":   ("resumo_gestao.py", "resumo de gestão do dia", 900, False, "semanal"),
    "despacho": ("despacho.py", "fila de OS por prioridade e sugestão de técnico", 300, False, None),
    "cobranca": ("cobranca.py", "inadimplência por atraso e por ciclo (só totais)", 300, False, None),
    "sentinela": ("sentinela.py", "saúde da VM, do bot e dos relatórios", 120, False, None),
    "consulta": ("consultas.py", "perguntas rápidas (recebido, OS abertas/fechadas, contratos)", 300, False, None),
    "leads":    ("cruzar_leads.py", "leads do Chatmix que não foram abertos no SGP (mande antes a planilha do SGP aqui)",
                 600, False, None),
    "avaliacao": ("analisar_atendimentos.py", "avaliação completa dos atendimentos: erros por tipo e por atendente", 600, False, None),
    "comodato": ("explorar_comodato.py", "teste: o SGP informa equipamento/comodato por contrato? (só nomes de campos)", 300, False, None),
    "ativacoes": ("relatorio_ativacoes.py", "ativações (contratos novos) e cancelamentos do ano, mês a mês", 300, False, None),
}
APELIDOS = {
    "ativacoes": "ativacoes", "ativações": "ativacoes", "ativacao": "ativacoes", "ativação": "ativacoes",
    "cancelamentos": "ativacoes", "cancelamento": "ativacoes",
    "comodato": "comodato",
    "avaliacao": "avaliacao", "avaliação": "avaliacao", "avaliar": "avaliacao", "treinamento": "avaliacao",
    "caixa": "caixa", "contas": "caixa", "pagar": "caixa", "pagamentos": "caixa",
    "auditor": "auditor", "auditoria": "auditor", "atendimento": "auditor", "atendimentos": "auditor",
    "operacao": "operacao", "operação": "operacao", "painel": "operacao", "os": "operacao",
    "gestao": "gestao", "gestão": "gestao", "resumo": "gestao",
    "despacho": "despacho", "prioridade": "despacho", "prioridades": "despacho", "fila": "despacho",
    "cobranca": "cobranca", "cobrança": "cobranca", "inadimplencia": "cobranca", "inadimplência": "cobranca",
    "sentinela": "sentinela", "saude": "sentinela", "saúde": "sentinela", "sistema": "sentinela",
    "leads": "leads", "lead": "leads", "cruzar": "leads",
}
AJUDA_PALAVRAS = {"ajuda", "help", "start", "agentes", "menu"}
ocupado = threading.Lock()  # um relatório por vez (o Chatmix só aceita 2 consultas por minuto)


# ------------------------------------------------------------------------ datas
MESES = {m: i for i, m in enumerate("janeiro fevereiro marco abril maio junho julho agosto setembro outubro "
                                    "novembro dezembro".split(), 1)}
DIAS_SEMANA = {"segunda": 0, "terca": 1, "quarta": 2, "quinta": 3, "sexta": 4, "sabado": 5, "domingo": 6}
_UN = "um dois tres quatro cinco seis sete oito nove".split()
_DE = "dez onze doze treze quatorze quinze dezesseis dezessete dezoito dezenove".split()
NUMEROS_EXTENSO = {**{w: i for i, w in enumerate(_UN, 1)}, "primeiro": 1, **{w: 10 + i for i, w in enumerate(_DE)},
                   "vinte": 20, "trinta": 30}
for _d, _n in (("vinte", 20), ("trinta", 30)):
    for _i, _w in enumerate(_UN, 1):
        NUMEROS_EXTENSO[f"{_d} e {_w}"] = _n + _i
NUMEROS_EXTENSO["trinta e um"] = 31


def sem_acento(t):
    return "".join(c for c in unicodedata.normalize("NFD", t.lower()) if unicodedata.category(c) != "Mn")


def _proxima_ocorrencia(dia, hoje, mes=None):
    """Próxima data (a partir de hoje) com esse dia do mês; com mês dado, o primeiro ano em que a data existe."""
    a, m = hoje.year, hoje.month
    for _ in range(30):
        if mes is None or m == mes:
            try:
                d = date(a, m, dia)
                if d >= hoje:
                    return d
            except ValueError:
                pass
        m += 1
        if m > 12:
            a, m = a + 1, 1
    return None


def extrair_data(texto, hoje=None):
    """Acha uma data no texto: 'hoje', 'amanhã', 'depois de amanhã', 'ontem', 'sexta', 'dia 20', 'dia 20 de dezembro',
    '20/11', '20/11/2026', '2026-11-20'. Devolve date ou None."""
    hoje = hoje or datetime.now(TZ).date()
    t = sem_acento(texto)
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", t)
    if m:
        try:
            return date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            return None
    m = re.search(r"\b(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2,4}))?\b", t)
    if m:
        d, mes = int(m[1]), int(m[2])
        if m[3]:
            ano = int(m[3]) + (2000 if int(m[3]) < 100 else 0)
            try:
                return date(ano, mes, d)
            except ValueError:
                return None
        return _proxima_ocorrencia(d, hoje, mes) if 1 <= mes <= 12 else None
    if "depois de amanha" in t:
        return hoje + timedelta(days=2)
    if re.search(r"\bamanha\b", t):
        return hoje + timedelta(days=1)
    if re.search(r"\bontem\b", t):
        return hoje - timedelta(days=1)
    if re.search(r"\bhoje\b", t):
        return hoje
    m = re.search(rf"\b(\d{{1,2}})\s+de\s+({'|'.join(MESES)})\b", t)
    if m and 1 <= int(m[1]) <= 31:
        return _proxima_ocorrencia(int(m[1]), hoje, MESES[m[2]])
    ext = "|".join(sorted(NUMEROS_EXTENSO, key=len, reverse=True))
    m = re.search(rf"\bdia\s+(\d{{1,2}}|{ext})\b(?:\s+de\s+({'|'.join(MESES)}))?", t)
    if m:
        d = int(m[1]) if m[1].isdigit() else NUMEROS_EXTENSO[m[1]]
        return _proxima_ocorrencia(d, hoje, MESES[m[2]] if m[2] else None) if 1 <= d <= 31 else None
    for nome, wd in DIAS_SEMANA.items():
        if re.search(rf"\b{nome}\b", t):
            return hoje + timedelta(days=(wd - hoje.weekday()) % 7 or 7)
    return None


def pede_semana(texto):
    t = sem_acento(texto)
    return bool(re.search(r"\b(semana|proximos dias|proximos 7 dias|proximos sete dias)\b", t))


# ------------------------------------------------------------------ perguntas
def extrair_periodo(texto, hoje=None):
    """'hoje', 'ontem', 'esta semana', 'semana passada', 'este mês', 'mês passado', 'últimos 15 dias', datas."""
    hoje = hoje or datetime.now(TZ).date()
    t = sem_acento(texto)
    ini_sem = hoje - timedelta(days=hoje.weekday())
    if re.search(r"semana passada", t):
        return ini_sem - timedelta(days=7), ini_sem - timedelta(days=1)
    if re.search(r"mes passado", t):
        fim = hoje.replace(day=1) - timedelta(days=1)
        return fim.replace(day=1), fim
    m = re.search(r"ultimos?\s+(\d{1,3})\s+dias", t)
    if m:
        return hoje - timedelta(days=int(m[1]) - 1), hoje
    if re.search(r"\bsemana\b", t):
        return ini_sem, hoje
    if re.search(r"\bmes\b", t):
        return hoje.replace(day=1), hoje
    d = extrair_data(texto, hoje)
    return (d, d) if d else (hoje, hoje)


INTENCOES = (  # (padrão no texto sem acento, agente, intenção da consulta)
    (r"\b(os|ordens?)\b.*\b(fechad\w*|finalizad\w*|encerrad\w*|feit\w*)|\b(fechou|fecharam|finalizaram)\b", "consulta", "os_fechadas"),
    (r"\b(os|ordens?)\b.*\b(abert\w*|pendente\w*|aguardando)|\b(abert\w*|pendente\w*)\b.*\b(os|ordens?)\b", "consulta", "os_abertas"),
    (r"\b(receb\w*|arrecad\w*|entrou|entrada)\b", "consulta", "recebido"),
    (r"inadimpl|devendo|calote|em atraso", "cobranca", None),
    (r"\bcontratos?\b|clientes? ativos?|quantos clientes|base de clientes", "consulta", "contratos"),
    (r"quem vai|qual os (primeiro|fazer)|tecnico para|despacho", "despacho", None),
    (r"tudo (certo|ok)|servidor|\bvm\b|esta funcionando", "sentinela", None),
)


def detectar_consulta(texto, hoje=None):
    """Perguntas em linguagem natural ('quanto recebemos esta semana?') -> (agente, argumentos) ou (None, [])."""
    t = sem_acento(texto)
    for padrao, agente, intencao in INTENCOES:
        if re.search(padrao, t):
            if agente != "consulta":
                return agente, []
            ini, fim = extrair_periodo(texto, hoje)
            return agente, [intencao, ini.isoformat(), fim.isoformat()]
    return None, []


# -------------------------------------------------------------------- Telegram
def tg(metodo, **dados):
    req = urllib.request.Request(f"{API}/bot{TOKEN}/{metodo}", data=json.dumps(dados).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=70) as r:
        return json.loads(r.read().decode("utf-8"))


def responder(chat, texto):
    """Envia em pedaços de até 3800 caracteres, quebrando nas linhas."""
    pedaco = ""
    for linha in texto.split("\n"):
        while len(linha) > LIMITE_TELEGRAM:  # linha gigante: corta em pedaços
            if pedaco.strip():
                enviar(chat, pedaco)
                pedaco = ""
            enviar(chat, linha[:LIMITE_TELEGRAM])
            linha = linha[LIMITE_TELEGRAM:]
        if len(pedaco) + len(linha) + 1 > LIMITE_TELEGRAM:
            enviar(chat, pedaco)
            pedaco = ""
        pedaco += linha + "\n"
    if pedaco.strip():
        enviar(chat, pedaco)


def negrito(texto):
    """*texto* (formato do WhatsApp) vira negrito do Telegram; o resto é escapado para não quebrar o HTML."""
    return re.sub(r"\*(\S(?:[^*\n]*?\S)?)\*", r"<b>\1</b>", html.escape(texto, quote=False))


def enviar(chat, texto):
    texto = texto.strip() or "(vazio)"
    try:
        try:
            tg("sendMessage", chat_id=chat, text=negrito(texto), parse_mode="HTML")
        except urllib.error.HTTPError as e:
            if e.code != 400:
                raise
            tg("sendMessage", chat_id=chat, text=texto)  # se o Telegram recusar a formatação, vai como texto puro
    except Exception as e:  # nunca imprime a URL (ela contém o token)
        print(f"Falha ao enviar mensagem: {type(e).__name__}", file=sys.stderr, flush=True)


# ------------------------------------------------------------------- agentes
def texto_ajuda():
    L = ["Agentes da Ferreira Telecom. Mande o nome (texto ou áudio):", ""]
    for nome, (_, desc, _, _, extra) in AGENTES.items():
        if nome != "consulta":
            L.append(f"/{nome} - {desc}" + (f" (ou /{nome} {extra})" if extra else ""))
    L += ["", "O caixa aceita data: /caixa amanhã, /caixa dia 20, /caixa 15/12, /caixa sexta, /caixa semana",
          "", "Leads: mande aqui a planilha de leads do SGP (.xlsx ou .csv) OU copie a tabela da tela Pré-cadastro do SGP e cole numa "
          "mensagem (uma página por vez), e depois escreva: cruzar leads. Para apagar tudo da VM: apagar leads.",
          "", "Ensinar a avaliação dos atendimentos: regra E05 errada | certa | desativar | ativar (2 votos 'errada' desligam a regra).",
          "", "Feedback da auditoria: toque nos botões que vêm depois do relatório das 7h05. Para rever o que você respondeu: feedback.",
          "", "Também respondo perguntas, por texto ou áudio:",
          "- quanto recebemos esta semana? / hoje / mês passado",
          "- quantas OS abertas? / quantas OS fechadas ontem?",
          "- quantos contratos temos?",
          "", "Os relatórios de atendimento e gestão levam 1 a 2 minutos."]
    return "\n".join(L)


def interpretar(texto):
    """Devolve (agente, argumentos) ou ('ajuda', []) ou (None, mensagem de erro)."""
    palavras = re.findall(r"[\wçãõáéíóúâêôà-]+", texto.lower())
    if not palavras:
        return "ajuda", []
    primeira = palavras[0].split("@")[0]
    if primeira in AJUDA_PALAVRAS:
        return "ajuda", []
    agente = APELIDOS.get(primeira)
    if not agente:
        agente, args = detectar_consulta(texto)
        if agente:
            return agente, args
        return None, "Não reconheci o pedido. Mande /ajuda para ver o que eu sei fazer."
    _, _, _, aceita_data, extra = AGENTES[agente]
    args = []
    resto = re.sub(r"^\s*/?\S+", "", texto, count=1).strip()
    if agente == "caixa" and pede_semana(resto):
        return agente, ["--semana"]
    if aceita_data:
        d = extrair_data(resto) or (extrair_data("dia " + resto) if re.fullmatch(r"\d{1,2}", resto.strip()) else None)
        if d:
            args.append(d.isoformat())
    if agente == "despacho":
        n = re.search(r"\b(\d{1,2})\b", resto)
        if n:
            args.append(n[1])
    if extra and agente != "caixa" and extra in palavras[1:]:
        args.append("--" + extra)
    return agente, args


def preparar_saida():
    """Os relatórios do bot são salvos numa pasta só do bot (os arquivos do cron das 7h pertencem ao root e este
    usuário não pode sobrescrevê-los). O histórico do resumo de gestão é copiado só para leitura (comparações)."""
    principal = os.environ.get("RELATORIO_DIR", "relatorios")
    pasta = os.environ.get("BOT_SAIDA_DIR", os.path.join(principal, "bot"))
    os.makedirs(pasta, exist_ok=True)
    hist = os.path.join(principal, "historico_resumo.json")
    try:
        if os.path.exists(hist):
            shutil.copyfile(hist, os.path.join(pasta, "historico_resumo.json"))
    except OSError:
        pass
    env = dict(os.environ)
    env["RELATORIO_DIR"] = pasta
    return env


def executar(chat, agente, args):
    script, desc, limite, _, _ = AGENTES[agente]
    if agente == "consulta" and len(args) == 3:
        i, f = date.fromisoformat(args[1]), date.fromisoformat(args[2])
        enviar(chat, "Período entendido: " + (i.strftime("%d/%m/%Y") if i == f else f"{i:%d/%m/%Y} a {f:%d/%m/%Y}"))
    for a in args if agente == "caixa" else []:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", a):
            d = date.fromisoformat(a)
            enviar(chat, f"Data entendida: {['segunda','terça','quarta','quinta','sexta','sábado','domingo'][d.weekday()]}, "
                         f"{d.strftime('%d/%m/%Y')}")
    if not ocupado.acquire(blocking=False):
        responder(chat, "Já estou gerando outro relatório. Aguarde ele terminar e peça de novo.")
        return
    try:
        if agente in ("auditor", "gestao"):
            responder(chat, f"Gerando: {desc}. Leva 1 a 2 minutos...")
        try:
            env = preparar_saida()
            cmd = [PY, os.path.join(DIR_APP, script), "--sem-envio", *args]
            if agente == "leads":
                cmd, aviso = comando_leads()
                if not cmd:
                    responder(chat, aviso)
                    return
                if nota_coleta():
                    enviar(chat, nota_coleta())
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=limite, env=env)
        except subprocess.TimeoutExpired:
            responder(chat, f"O agente {agente} demorou mais de {limite // 60} minutos e foi interrompido.")
            return
        if r.returncode != 0:
            erro = (r.stderr or r.stdout).strip().splitlines()[-1:] or ["sem detalhes"]
            responder(chat, f"O agente {agente} terminou com erro: {erro[0][:300]}")
            return
        corpo = r.stdout.split("\n\nSalvo em ")[0].strip()
        for parte in corpo.split("\n\n--------\n\n"):  # o resumo de gestão tem 2 mensagens
            responder(chat, parte)
            time.sleep(1)
        if agente == "avaliacao":
            try:
                import comum
                dia = datetime.now(TZ).strftime("%Y%m%d")
                comum.telegram_enviar_botoes(
                    "A avaliação ajudou? Toque e, se quiser, escreva uma frase. Isso ajusta as próximas.",
                    [[("✅ Certa", f"fb:ana-{dia}:ok"), ("❌ Tem erro", f"fb:ana-{dia}:erro"),
                      ("➕ Faltou algo", f"fb:ana-{dia}:falta")]])
            except Exception:
                pass
    finally:
        ocupado.release()


# ------------------------------------------------------------------------ loop
# ------------------------------------------------------------------ leads (planilha do SGP)
def _linhas(arq):
    try:
        with open(arq, encoding="utf-8") as f:
            return sum(1 for l in f if l.strip())
    except OSError:
        return 0


def nota_coleta():
    """Aviso quando a coleta do Chatmix ainda não terminou (o cruzamento vale só para o que já foi baixado)."""
    total = _linhas(os.path.join(COLETA_DIR, "atendimentos.jsonl"))
    feitos = _linhas(os.path.join(COLETA_DIR, "conversas_ok.txt")) + _linhas(os.path.join(COLETA_DIR, "falhas.txt"))
    if total and feitos < total:
        return (f"Atenção: a coleta do Chatmix ainda está em andamento ({feitos} de {total} atendimentos com conversa "
                "baixada). O resultado vale só para eles; peça de novo quando a coleta terminar.")
    return ""


def _arquivos_sgp():
    try:
        return sorted((os.path.join(LEADS_DIR, f) for f in os.listdir(LEADS_DIR) if f.startswith("sgp_leads_")),
                      key=os.path.getmtime)
    except OSError:
        return []


def _importar_cl():
    if DIR_APP not in sys.path:
        sys.path.insert(0, DIR_APP)
    import cruzar_leads as cl
    return cl


def texto_lista_sgp(titulo, cl):
    """Resposta ao dono depois de receber uma lista do SGP: modo, quantidade e período (nunca nomes nem telefones)."""
    try:
        info = cl.resumo_lista_sgp(_arquivos_sgp())
    except SystemExit as e:   # arquivos com formatos diferentes
        return f"{titulo}\n{e}\nEscreva 'apagar leads' e mande de novo, só em um formato."
    per = f"{info['ini']:%d/%m/%Y} a {info['fim']:%d/%m/%Y}" if info["ini"] else "sem datas legíveis"
    if info["modo"] == "nome":
        st = ", ".join(f"{k}: {v}" for k, v in sorted(info["status"].items(), key=lambda kv: -kv[1]))
        L = [titulo,
             f"Total guardado: {info['n']} cadastro(s) (sem contar repetidos), de {per}.",
             f"Situação: {st}." if st else "",
             "Esta lista não tem telefone, então o cruzamento vai ser por NOME e data (menos preciso).",
             "Confira se o total bate com o que o SGP mostra. Se a tela tem mais páginas, clique em Seguinte, copie e cole "
             "de novo (pode colar quantas vezes quiser; repetidos são ignorados).",
             "Quando terminar, escreva: cruzar leads."]
    else:
        c = info["colunas"]
        L = [titulo,
             f"Total: {info['n']} linha(s), de {per}.",
             "Colunas reconhecidas: telefone = " + (f"'{c.get('telefone')}'" if c.get("telefone") else "NÃO ACHEI")
             + " | data = " + (f"'{c.get('data')}'" if c.get("data") else "NÃO ACHEI")
             + " | vendedor = " + (f"'{c.get('vendedor')}'" if c.get("vendedor") else "não achei"),
             "Para cruzar com as conversas do Chatmix, escreva: cruzar leads."]
    n = nota_coleta()
    if n:
        L.append(n)
    return "\n".join(x for x in L if x)


def eh_tabela_colada(texto, cl):
    """Mensagem de texto que parece a tabela copiada do SGP: 3 ou mais datas dd/mm/aaaa."""
    return not texto.startswith("/") and len(cl._DATA_BR.findall(texto)) >= 3


def tratar_texto_colado(chat, texto, cl):
    os.makedirs(LEADS_DIR, mode=0o700, exist_ok=True)
    destino = os.path.join(LEADS_DIR, f"sgp_leads_colado_{datetime.now(TZ):%Y%m%d_%H%M%S_%f}.txt")
    with open(destino, "w", encoding="utf-8") as f:
        f.write(texto + "\n")
    os.chmod(destino, 0o600)
    try:
        info = cl.resumo_lista_sgp([destino])
    except SystemExit:
        info = {"n": 0}
    except Exception as e:  # nada do conteúdo vai para o log
        print(f"Falha ao ler a tabela colada: {type(e).__name__}", file=sys.stderr, flush=True)
        info = {"n": 0}
    if not info.get("n"):
        os.remove(destino)
        enviar(chat, "Não consegui achar cadastros nesse texto (preciso de linhas com nome e data dd/mm/aaaa). "
                     "Copie a tabela inteira da tela do SGP, a partir do cabeçalho Nome, e cole de novo.")
        return
    enviar(chat, texto_lista_sgp(f"Recebi a tabela colada: {info['n']} linha(s) com data. Guardei só nesta VM (pasta privada).", cl))


def comando_leads():
    """Monta o comando do cruzamento de leads. Devolve (comando, None) ou (None, mensagem para o dono)."""
    arqs = _arquivos_sgp()
    if not arqs:
        return None, ("Ainda não recebi a lista de leads do SGP. Mande o arquivo (.xlsx ou .csv) aqui no Telegram, ou copie "
                      "a tabela da tela Pré-cadastro e cole numa mensagem. Depois escreva: cruzar leads.")
    conv = os.path.join(COLETA_DIR, "conversas.jsonl")
    if not os.path.exists(conv) or not os.path.getsize(conv):
        return None, ("A coleta das conversas do Chatmix ainda não baixou nada. Quando começar a baixar, peça de novo. "
                      "(Para iniciar a coleta: bash /opt/relatorio-sgp/iniciar_coleta.sh 15, como root.)")
    return [PY, os.path.join(DIR_APP, "cruzar_leads.py"), "--sgp", *arqs, "--extrair-conversas", conv,
            "--nomes", os.path.join(COLETA_DIR, "PRIVADO_nomes.jsonl"),
            "--atendimentos", os.path.join(COLETA_DIR, "atendimentos.jsonl"),
            "--telefones", os.path.join(COLETA_DIR, "PRIVADO_telefones.jsonl"),
            "--saida-chatmix", os.path.join(LEADS_DIR, "leads_chatmix.csv"),
            "--saida", os.path.join(LEADS_DIR, "relatorio"), "--protocolos"], None


def baixar_arquivo(file_id, destino, limite=20_000_000):
    caminho = tg("getFile", file_id=file_id)["result"]["file_path"]
    with urllib.request.urlopen(f"{API}/file/bot{TOKEN}/{caminho}", timeout=120) as r:
        dados = r.read(limite + 1)
    if len(dados) > limite:
        raise ValueError("arquivo grande demais")
    with open(destino, "wb") as f:
        f.write(dados)
    os.chmod(destino, 0o600)


def tratar_arquivo(chat, doc):
    """Planilha de leads do SGP enviada pelo dono: fica só nesta VM (pasta privada) e as colunas são conferidas."""
    nome = doc.get("file_name") or "arquivo"
    ext = os.path.splitext(nome)[1].lower()
    if ext == ".xls":
        enviar(chat, "Esse formato (.xls) é antigo. Abra no Excel, use Salvar como, escolha .xlsx ou .csv e mande de novo.")
        return
    if ext not in EXT_TABELA:
        enviar(chat, "Recebi o arquivo, mas só sei ler a planilha de leads do SGP em .xlsx ou .csv.")
        return
    if (doc.get("file_size") or 0) > 20_000_000:
        enviar(chat, "Arquivo grande demais para o Telegram (limite de 20 MB). Exporte só o período dos últimos 45 dias.")
        return
    os.makedirs(LEADS_DIR, mode=0o700, exist_ok=True)
    destino = os.path.join(LEADS_DIR, f"sgp_leads_{datetime.now(TZ):%Y%m%d_%H%M%S}{ext}")
    cl = None
    try:
        baixar_arquivo(doc["file_id"], destino)
        cl = _importar_cl()
        info = cl.resumo_lista_sgp([destino])
    except SystemExit:
        info = {"n": 0}
    except Exception as e:  # nada do conteúdo vai para o log
        print(f"Falha ao receber a planilha: {type(e).__name__}", file=sys.stderr, flush=True)
        if os.path.exists(destino):
            os.remove(destino)
        enviar(chat, "Não consegui ler esse arquivo. Confira se é a lista de leads (.xlsx ou .csv) e mande de novo.")
        return
    if not info.get("n"):
        cab = []
        try:
            tab = cl.ler_tabela(destino)
            cab = list(tab[0])[:30] if tab else []
        except Exception:
            pass
        os.remove(destino)
        enviar(chat, "Não achei telefone nem nome com data dd/mm/aaaa nesse arquivo, então não guardei."
               + (f" As colunas dele são: {', '.join(cab)}." if cab else " Ele parece vazio.")
               + " Confira o período e os filtros da exportação e mande de novo.")
        return
    enviar(chat, texto_lista_sgp(f"Recebi *{nome}*. Guardei só nesta VM (pasta privada).", cl))


def apagar_leads(chat):
    apagados = 0
    for f in (os.listdir(LEADS_DIR) if os.path.isdir(LEADS_DIR) else []):
        if f.startswith("sgp_leads_") or f == "leads_chatmix.csv":
            try:
                os.remove(os.path.join(LEADS_DIR, f))
                apagados += 1
            except OSError:
                pass
    enviar(chat, f"Apaguei {apagados} arquivo(s) de leads desta VM (listas do SGP e a lista do Chatmix com telefone e nome). "
                 "Os relatórios por protocolo (só com os 4 últimos dígitos) continuam guardados.")


# ------------------------------------------------------------- feedback da auditoria
aguardando_nota = {}   # chat -> {"auditoria": id, "avaliacao": "erro"|"falta"}


def registrar_feedback(reg):
    pasta = preparar_saida()["RELATORIO_DIR"]
    reg = {"quando": datetime.now(TZ).isoformat(timespec="seconds"), **reg}
    with open(os.path.join(pasta, FEEDBACK_ARQ), "a", encoding="utf-8") as f:
        f.write(json.dumps(reg, ensure_ascii=False) + "\n")


def tratar_regra(chat, texto):
    """'regra E05 errada|certa|desativar|ativar': o dono ensina a avaliação dos atendimentos. Vale na próxima análise."""
    m = re.fullmatch(r"regra\s+(e\d{2})\s+(errada|certa|desativar|ativar)", sem_acento(texto.lower()).strip("/ "))
    if not m:
        return False
    registrar_feedback_regra({"regra": m[1].upper(), "voto": m[2]})
    msg = {"errada": "Anotado: regra marcada como errada. Com 2 votos assim ela se desliga sozinha.",
           "certa": "Anotado: regra confirmada.",
           "desativar": "Regra desligada. Para ligar de novo: regra %s ativar." % m[1].upper(),
           "ativar": "Regra ligada de novo."}[m[2]]
    enviar(chat, msg)
    return True


def registrar_feedback_regra(reg):
    pasta = preparar_saida()["RELATORIO_DIR"]
    reg = {"quando": datetime.now(TZ).isoformat(timespec="seconds"), **reg}
    with open(os.path.join(pasta, "regras_feedback.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(reg, ensure_ascii=False) + "\n")


def mostrar_feedback(chat, quantos=10):
    """Mostra as últimas respostas do dono às auditorias (para ele conferir e para a próxima auditoria usar)."""
    arq = os.path.join(preparar_saida()["RELATORIO_DIR"], FEEDBACK_ARQ)
    try:
        with open(arq, encoding="utf-8") as f:
            regs = [json.loads(l) for l in f if l.strip()][-quantos:]
    except OSError:
        regs = []
    if not regs:
        enviar(chat, "Ainda não há respostas de feedback. Elas aparecem aqui depois que você tocar nos botões abaixo "
                     "do relatório de auditoria das 7h05.")
        return
    nomes = {"ok": "Certa", "erro": "Tem erro", "falta": "Faltou algo"}
    L = ["Últimas respostas às auditorias:"]
    for r in regs:
        try:
            quando = datetime.fromisoformat(r.get("quando", "")).strftime("%d/%m %H:%M")
        except ValueError:
            quando = "?"
        L.append(f"- {quando} | {r.get('auditoria', '?')} | {nomes.get(r.get('avaliacao'), '?')}"
                 + (f" | {r['nota']}" if r.get("nota") else ""))
    enviar(chat, "\n".join(L))


def tratar_botao(cq):
    """Resposta do dono aos botões 'Certa / Tem erro / Faltou algo' que vêm depois da auditoria diária."""
    if not DONO or str((cq.get("from") or {}).get("id", "")) != DONO:
        return
    try:
        tg("answerCallbackQuery", callback_query_id=cq["id"])
    except Exception:
        pass
    m = re.fullmatch(r"fb:([\w-]{1,40}):(ok|erro|falta)", cq.get("data") or "")
    if not m or not cq.get("message"):
        return
    chat, aud, aval = cq["message"]["chat"]["id"], m[1], m[2]
    registrar_feedback({"auditoria": aud, "avaliacao": aval})
    if aval == "ok":
        aguardando_nota.pop(chat, None)
        enviar(chat, "Obrigado! Registrei que a auditoria estava certa.")
    else:
        aguardando_nota[chat] = {"auditoria": aud, "avaliacao": aval}
        enviar(chat, "Anotado. Em uma frase: " + ("o que está errado?" if aval == "erro" else "o que faltou?")
                     + " (Se não quiser escrever, é só ignorar.)")


# ------------------------------------------------------------------------ áudio
WHISPER_PY = os.environ.get("WHISPER_PY", "/opt/whisper/bin/python")
AMBIGUAS = {"os", "painel", "pagar", "fila", "prioridade", "prioridades", "sistema", "resumo"}  # palavras comuns na fala: só valem como PRIMEIRA palavra
MAX_SEGUNDOS_AUDIO = 60


def interpretar_voz(texto):
    """Na fala o agente pode vir em qualquer ponto da frase ('me mostra o caixa de hoje')."""
    palavras = re.findall(r"[\wçãõáéíóúâêôà-]+", texto.lower())
    if not palavras:
        return None, []
    if palavras[0] in APELIDOS or palavras[0] in AJUDA_PALAVRAS:
        return interpretar(texto)
    for p in palavras:
        if p in APELIDOS and p not in AMBIGUAS:
            agente = APELIDOS[p]
            extra = AGENTES[agente][4]
            if agente == "caixa":
                if pede_semana(texto):
                    return agente, ["--semana"]
                d = extrair_data(texto)
                return agente, [d.isoformat()] if d else []
            args = ["--" + extra] if extra and (extra in palavras or "semana" in palavras) else []
            return agente, args
        if p in AJUDA_PALAVRAS:
            return "ajuda", []
    return detectar_consulta(texto)


def baixar_audio(file_id):
    caminho = tg("getFile", file_id=file_id)["result"]["file_path"]
    with urllib.request.urlopen(f"{API}/file/bot{TOKEN}/{caminho}", timeout=60) as r:
        dados = r.read(10_000_000)
    fd, arquivo = tempfile.mkstemp(suffix=".oga")
    with os.fdopen(fd, "wb") as f:
        f.write(dados)
    return arquivo


def transcrever(chat, voz):
    """Devolve o texto falado, ou None (e avisa o motivo)."""
    script = os.path.join(DIR_APP, "transcrever.py")
    if not (os.path.exists(WHISPER_PY) and os.path.exists(script)):
        enviar(chat, "A transcrição de áudio ainda não está instalada na VM. Escreva o nome do agente por enquanto.")
        return None
    if (voz.get("duration") or 0) > MAX_SEGUNDOS_AUDIO:
        enviar(chat, f"Áudio longo demais (limite de {MAX_SEGUNDOS_AUDIO} segundos). Mande um áudio curto, só com o pedido.")
        return None
    arquivo = None
    try:
        arquivo = baixar_audio(voz["file_id"])
        r = subprocess.run([WHISPER_PY, script, arquivo], capture_output=True, text=True, timeout=240)
        texto = r.stdout.strip()
        if r.returncode != 0 or not texto:
            enviar(chat, "Não consegui entender o áudio. Tente falar mais perto do microfone ou escreva o pedido.")
            return None
        return texto
    except subprocess.TimeoutExpired:
        enviar(chat, "A transcrição demorou demais e foi interrompida. Tente um áudio mais curto.")
    except Exception as e:
        print(f"Falha na transcrição: {type(e).__name__}", file=sys.stderr, flush=True)
        enviar(chat, "Não consegui processar o áudio agora.")
    finally:
        if arquivo:
            try:
                os.remove(arquivo)
            except OSError:
                pass
    return None


def tratar_audio(chat, voz):
    texto = transcrever(chat, voz)
    if not texto:
        return
    agente, args = interpretar_voz(texto)
    if agente == "ajuda":
        enviar(chat, f"Entendi: \"{texto}\"\n\n" + texto_ajuda())
    elif agente is None:
        enviar(chat, f"Entendi: \"{texto}\"\nMas não reconheci um agente. Diga o nome dele (caixa, auditor, "
                     "operação ou gestão). /ajuda mostra a lista.")
    else:
        enviar(chat, f"Entendi: \"{texto}\" -> {agente}")
        executar(chat, agente, args)


def km_rastreador(chat, t):
    """'km semana passada', 'km semana', 'km ontem', 'km hoje', 'km mes', 'km 23/11 a 29/11'."""
    hoje = date.today()
    m = re.findall(r"(\d{1,2})/(\d{1,2})", t)
    if len(m) >= 2:
        ini, fim = date(hoje.year, int(m[0][1]), int(m[0][0])), date(hoje.year, int(m[1][1]), int(m[1][0]))
    elif len(m) == 1:
        ini = fim = date(hoje.year, int(m[0][1]), int(m[0][0]))
    elif "semana passada" in t or "ultima semana" in t:
        ini = hoje - timedelta(days=hoje.weekday() + 7)
        fim = ini + timedelta(days=6)
    elif "semana" in t:
        ini, fim = hoje - timedelta(days=hoje.weekday()), hoje
    elif "ontem" in t:
        ini = fim = hoje - timedelta(days=1)
    elif "hoje" in t:
        ini = fim = hoje
    elif "mes" in t:
        ini, fim = hoje.replace(day=1), hoje
    else:
        enviar(chat, "Exemplos: km semana passada, km semana, km ontem, km hoje, km mes, km 23/11 a 29/11.")
        return
    try:
        r = subprocess.run([PY, os.path.join(DIR_APP, "mobiltracker.py"), "--periodo", ini.isoformat(), fim.isoformat()],
                           capture_output=True, text=True, timeout=300, env=dict(os.environ))
    except subprocess.TimeoutExpired:
        enviar(chat, "A consulta de km demorou demais e foi interrompida.")
        return
    enviar(chat, (r.stdout.strip() or (r.stderr.strip().splitlines() or ["sem resposta"])[-1])[:3500])


def testar_rastreador(chat):
    """Roda mobiltracker.py --testar (só leitura; só nomes de veículos e km, sem chave nem coordenadas)."""
    try:
        r = subprocess.run([PY, os.path.join(DIR_APP, "mobiltracker.py"), "--testar"], capture_output=True, text=True, timeout=180, env=dict(os.environ))
    except subprocess.TimeoutExpired:
        enviar(chat, "O teste do rastreador demorou demais e foi interrompido.")
        return
    saida = (r.stdout + ("\n" + r.stderr if r.returncode else "")).strip()
    enviar(chat, "Teste do rastreador:\n" + (saida[:3500] or "sem resposta"))


def tratar(msg):
    chat = msg["chat"]["id"]
    quem = str((msg.get("from") or {}).get("id", ""))
    if not DONO:  # modo de descoberta: só diz o número de quem escreveu
        enviar(chat, f"Seu número no Telegram é {quem}. Coloque-o em TELEGRAM_USER_ID no arquivo de configuração "
                     "e reinicie o bot.")
        return
    if quem != DONO:
        print(f"Mensagem ignorada de usuário não autorizado ({quem}).", file=sys.stderr, flush=True)
        return
    voz = msg.get("voice") or msg.get("audio")
    if voz:
        threading.Thread(target=tratar_audio, args=(chat, voz), daemon=True).start()
        return
    if msg.get("document"):
        threading.Thread(target=tratar_arquivo, args=(chat, msg["document"]), daemon=True).start()
        return
    texto = (msg.get("text") or "").strip()
    try:
        cl = _importar_cl()
        colado = eh_tabela_colada(texto, cl)
    except Exception:
        cl, colado = None, False
    if colado:
        threading.Thread(target=tratar_texto_colado, args=(chat, texto, cl), daemon=True).start()
        return
    if sem_acento(texto.lower()).strip("/ ") in ("apagar leads", "apagar a planilha", "apagar planilha"):
        apagar_leads(chat)
        return
    if sem_acento(texto.lower()).strip("/ ") in ("testar rastreador", "testar rastreamento", "testar mobiltracker", "rastreador"):
        threading.Thread(target=testar_rastreador, args=(chat,), daemon=True).start()
        return
    t_km = sem_acento(texto.lower()).strip("/ ")
    if t_km.startswith("km ") and any(x in t_km for x in ("semana", "ontem", "hoje", "mes", "dia", "/")):
        threading.Thread(target=km_rastreador, args=(chat, t_km), daemon=True).start()
        return
    if tratar_regra(chat, texto):
        return
    if sem_acento(texto.lower()).strip("/ ") in ("feedback", "ver feedback", "feedbacks"):
        mostrar_feedback(chat)
        return
    agente, args = interpretar(texto)
    if chat in aguardando_nota:  # a frase que o dono escreve depois de "Tem erro" / "Faltou algo"
        pend = aguardando_nota.pop(chat)
        if agente is None and texto and not texto.startswith("/"):
            registrar_feedback({**pend, "nota": texto[:600]})
            enviar(chat, "Registrado. Vou usar isso nas próximas auditorias.")
            return
    if agente == "ajuda":
        enviar(chat, texto_ajuda())
    elif agente is None:
        enviar(chat, args)
    else:
        threading.Thread(target=executar, args=(chat, agente, args), daemon=True).start()


def main():
    if not TOKEN:
        raise SystemExit("Falta definir a variável de ambiente TELEGRAM_TOKEN.")
    print("Bot iniciado." + ("" if DONO else " TELEGRAM_USER_ID vazio: modo de descoberta."), flush=True)
    offset = None
    while True:
        try:
            r = tg("getUpdates", timeout=50, offset=offset, allowed_updates=["message", "callback_query"])
            for u in r.get("result", []):
                offset = u["update_id"] + 1
                if u.get("message"):
                    tratar(u["message"])
                elif u.get("callback_query"):
                    tratar_botao(u["callback_query"])
        except urllib.error.HTTPError as e:
            print(f"Telegram respondeu erro {e.code}.", file=sys.stderr, flush=True)
            time.sleep(30 if e.code in (401, 404) else 5)
        except Exception as e:
            print(f"Falha de conexão ({type(e).__name__}); tentando de novo.", file=sys.stderr, flush=True)
            time.sleep(10)


if __name__ == "__main__":
    main()
