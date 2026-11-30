#!/usr/bin/env python3
"""
Coleta dos atendimentos RECENTES do Chatmix (padrão: últimos 15 dias) para a auditoria de atendimento
e para o cruzamento de leads Chatmix x SGP (cruzar_leads.py). Ferreira Telecom.

Só biblioteca padrão. Só LÊ o Chatmix. RETOMÁVEL: se parar (queda, reinício), é só rodar de novo.
O Chatmix limita a 2 chamadas por minuto: 15 dias levam algumas horas. Deixe rodando na VM.

Como funciona
  1) baixa a lista dos atendimentos encerrados nos últimos N dias (sem nome/telefone do cliente nos arquivos de análise);
  2) baixa as conversas, na ordem: primeiro atendimentos COM atendente, do mais novo para o mais antigo, depois os sem
     atendente (automação). Uma conversa do Chatmix traz o histórico inteiro do contato; por isso o script baixa
     UMA vez por telefone e separa as mensagens de cada atendimento (economiza chamadas).
  3) a qualquer momento já dá para usar o que foi baixado (os arquivos são gravados aos poucos).
Entre 06:58 e 07:45 o script PAUSA, porque os relatórios das 7h usam o mesmo limite do Chatmix.

Uso:
  python3 coletar_recentes_chatmix.py 15        coleta os últimos 15 dias (retomável)
  python3 coletar_recentes_chatmix.py status    mostra o andamento
Variáveis de ambiente: CHATMIX_DOMINIO, CHATMIX_PUBLIC (já vêm de /etc/relatorio-sgp.env)
Opcionais: COLETA_DIR (padrão /var/lib/relatorio-sgp/coleta15), CHATMIX_PAUSA_SEG (padrão 31)

Arquivos em COLETA_DIR:
  atendimentos.jsonl      um atendimento por linha (sem dados pessoais do cliente)
  conversas.jsonl         conversas anonimizadas, COM o horário de cada mensagem
  PRIVADO_telefones.jsonl telefone de cada atendimento (SÓ para o cruzamento de leads; NUNCA enviar)
  PRIVADO_nomes.jsonl     nomes só para mascarar (NUNCA enviar)
  conversas_ok.txt, lista_ok.txt, falhas.txt, coleta.lock   controle
Os arquivos para análise são atendimentos.jsonl e conversas.jsonl.
"""
import fcntl
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Fortaleza")
UA = "Mozilla/5.0 (compatible; FerreiraTelecom-Relatorio/1.0)"
PAUSA = float(os.environ.get("CHATMIX_PAUSA_SEG", "31"))
PASTA = os.environ.get("COLETA_DIR", "/var/lib/relatorio-sgp/coleta15")
PAGINAS_MAX = 20
PII_CHAVES = re.compile(r"(phone|fone|tel|whats|number|numero|email|mail|cpf|cnpj|document|address|endere|"
                        r"cep|contact|customer|client|name|nome|avatar|photo|url|link|media|file|jid|token)", re.I)
CHAVE_HORARIO = re.compile(r"(timestamp|created_?at|updated_?at|sent_?at|date|datetime|time)", re.I)
os.umask(0o077)  # arquivos só do dono


class ErroApi(Exception):
    def __init__(self, codigo, texto=""):
        super().__init__(f"Erro {codigo}: {texto}")
        self.codigo = codigo


# --------------------------------------------------------------------- Chatmix
_ultima = [0.0]


def _pausar_para_os_relatorios():
    agora = datetime.now(TZ)
    ini = agora.replace(hour=6, minute=58, second=0, microsecond=0)
    fim = agora.replace(hour=7, minute=45, second=0, microsecond=0)
    if ini <= agora < fim:
        print("Pausa: os relatórios das 7h usam o Chatmix; volto às 07:45.", flush=True)
        time.sleep((fim - agora).total_seconds())


def chamar(path, params):
    try:
        base, token = os.environ["CHATMIX_DOMINIO"].rstrip("/"), os.environ["CHATMIX_PUBLIC"]
    except KeyError as e:
        raise SystemExit(f"Falta definir a variável de ambiente {e.args[0]}.")
    q = urllib.parse.urlencode(params)
    req = urllib.request.Request(f"{base}/api-v2/public-api{path}" + (f"?{q}" if q else ""),
                                 headers={"X-Auth": token, "Accept": "application/json", "User-Agent": UA})
    falhas_rede = falhas_http = 0
    while True:
        _pausar_para_os_relatorios()
        espera = PAUSA - (time.time() - _ultima[0])
        if espera > 0:
            time.sleep(espera)  # respeita 2 chamadas por minuto
        _ultima[0] = time.time()
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and falhas_http < 6:
                falhas_http += 1
                time.sleep(PAUSA * 2)
                continue
            raise ErroApi(e.code, e.read().decode("utf-8", "ignore")[:200])
        except ValueError:
            raise ErroApi(0, "resposta que não é JSON")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            falhas_rede += 1
            if falhas_rede > 12:  # ~1h20 de rede fora
                raise SystemExit(f"Sem conexão com o Chatmix depois de várias tentativas: {getattr(e, 'reason', e)}")
            espera = min(30 * 2 ** (falhas_rede - 1), 600)
            print(f"Rede instável ({type(e).__name__}); nova tentativa em {espera}s", flush=True)
            time.sleep(espera)


def encerrados(ini, fim, pagina):
    return chamar("/attendances/closed", {"date_start": f"{ini} 00:00:00", "date_end": f"{fim} 23:59:59",
                                          "per_page": 50, "page": pagina})


def mensagens(att_id, pagina=None):
    return chamar(f"/attendances/{att_id}/messages", {"page": pagina} if pagina else {})


# ------------------------------------------------------------------- utilidades
def arquivo(nome):
    os.makedirs(PASTA, exist_ok=True)
    return os.path.join(PASTA, nome)


def ler_linhas(nome):
    try:
        with open(arquivo(nome), encoding="utf-8") as f:
            return [l.rstrip("\n") for l in f if l.strip()]
    except FileNotFoundError:
        return []


def anexar(nome, texto):
    with open(arquivo(nome), "a", encoding="utf-8") as f:
        f.write(texto + "\n")


def lista_de(r):
    if isinstance(r, list):
        return r
    if isinstance(r, dict):
        for k in ("data", "messages", "items", "results"):
            if isinstance(r.get(k), list):
                return r[k]
    return []


def ultima_pagina(r):
    return (r.get("meta") or {}).get("last_page", 1) if isinstance(r, dict) else 1


def avisar(texto):
    """Aviso ao dono no Telegram (só contagens). Nunca derruba a coleta."""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import comum
        comum.telegram_enviar(texto)
    except Exception:
        pass


# ------------------------------------------------------------------ anonimização
PADROES = [
    (re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+"), "[EMAIL]"),
    (re.compile(r"https?://\S+|www\.\S+"), "[LINK]"),
    (re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b"), "[CPF]"),
    (re.compile(r"\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b"), "[CNPJ]"),
    (re.compile(r"(?<!\d)(\+?55\s?)?\(?\d{2}\)?[\s.-]?9?\d{4}[\s.-]?\d{4}(?!\d)"), "[TELEFONE]"),
    (re.compile(r"\b\d{5}-?\d{3}\b"), "[CEP]"),
    (re.compile(r"\d{5,}"), "[NUMERO]"),
]
MARCA = {"FERREIRA", "TELECOM", "PIX", "ONU", "ONT", "CPF", "CNPJ", "LTDA", "SGP", "WIFI", "WI-FI", "FIBRA", "OLT", "LOS",
         "PPPOE", "IPTV", "TV", "SIM", "NAO", "NÃO", "OK", "OS", "ME", "EPP", "SA"}
_W = r"[A-ZÁÉÍÓÚÂÊÔÃÕÇ]{3,}"
RX_CAIXA_ALTA = re.compile(rf"\b{_W}(?:\s+(?:D[AEO]S?\s+)?{_W}){{1,5}}\b")


def _mascara_caixa_alta(m):
    return m.group(0) if all(p in MARCA for p in re.split(r"\s+", m.group(0))) else "[CLIENTE]"


def anonimizar(texto, nomes):
    texto = RX_CAIXA_ALTA.sub(_mascara_caixa_alta, texto)  # nomes completos escritos em MAIÚSCULAS
    for rx, rep in PADROES:
        texto = rx.sub(rep, texto)
    for n in sorted(nomes, key=len, reverse=True):
        texto = re.sub(rf"\b{re.escape(n)}\b", "[CLIENTE]", texto, flags=re.I)
    return texto


def dados_cliente(a):
    for k in ("client", "contact", "customer"):
        if isinstance(a.get(k), dict):
            return a[k]
    return {}


def nomes_para_mascarar(a):
    achados = set()
    for k, v in dados_cliente(a).items():
        if isinstance(v, str) and re.search(r"name|nome", k, re.I):
            achados.update(p for p in re.split(r"\s+", v) if len(p) >= 3)
    return achados


def telefone_de(a):
    d = dados_cliente(a)
    for k in ("phone", "telefone", "whatsapp", "number", "numero"):
        if d.get(k):
            return re.sub(r"\D", "", str(d[k]))
    return ""


def chave_fone(tel):
    d = re.sub(r"\D", "", tel or "")
    return d[-8:] if len(d) >= 8 else ""


def limpar_msg(m, nomes):
    """Mantém só campos simples e sem cara de dado pessoal; textos são anonimizados.
    O HORÁRIO da mensagem é mantido como veio (necessário para medir tempo de resposta)."""
    saida = {}
    for k, v in m.items():
        if CHAVE_HORARIO.fullmatch(k) and isinstance(v, (str, int, float)):
            saida[k] = v
        elif isinstance(v, str):
            if PII_CHAVES.search(k) and not re.search(r"(body|text|message|content|caption)", k, re.I):
                continue
            saida[k] = anonimizar(v, nomes)
        elif isinstance(v, (int, float, bool)) or v is None:
            saida[k] = v
        elif isinstance(v, dict) and k == "content":
            tipo = str(v.get("type") or "")
            txt = v.get("content")
            if isinstance(txt, str) and tipo.lower() in ("chat", "text", "texto", "") and len(txt) < 5000:
                saida[k] = {"type": tipo, "content": anonimizar(txt, nomes)}
            else:
                saida[k] = {"type": tipo, "content": f"[{tipo or 'midia'}]"}
        elif isinstance(v, dict):
            sub = {kk: vv for kk, vv in v.items() if isinstance(vv, (int, float, bool))
                   or (isinstance(vv, str) and re.search(r"(type|role|kind|direction)", kk, re.I))}
            if sub:
                saida[k] = sub
    return saida


# --------------------------------------------------------------------- fase: lista
def campos_seguros(a):
    u = a.get("user") or {}
    nomes = nomes_para_mascarar(a)
    saida = {
        "id": a.get("id"), "protocol": a.get("protocol"),
        "created_at": a.get("created_at"), "closed_at": a.get("closed_at"),
        "atendente": (u.get("first_name") or u.get("name") or "").strip().split(" ")[0] or None,
        "canal": (a.get("channel") or {}).get("name"),
        "classificacoes": [c.get("name") for c in a.get("classifications") or []],
        "pesquisas": [{"nota": s.get("satisfaction", s.get("rating")), "pergunta": s.get("question_text"),
                       "comentario": anonimizar((s.get("comments") or ""), nomes)}
                      for s in a.get("satisfaction_surveys") or []],
    }
    for k, v in a.items():
        if k not in saida and k not in ("user", "channel", "classifications", "satisfaction_surveys") \
                and not PII_CHAVES.search(k) and isinstance(v, (int, float, bool)):
            saida[k] = v
    return saida


def semanas(ini, fim):
    d = ini
    while d <= fim:
        e = min(d + timedelta(days=6), fim)
        yield d, e
        d = e + timedelta(days=1)


def fase_lista(dias):
    hoje = datetime.now(TZ).date()
    ini = hoje - timedelta(days=dias - 1)
    feitas = set(ler_linhas("lista_ok.txt"))
    ids = {json.loads(l).get("id") for l in ler_linhas("atendimentos.jsonl")}
    todas = list(semanas(ini, hoje))
    for n, (d, e) in enumerate(todas, 1):
        chave = f"{d}|{e}"
        if chave in feitas and e < hoje:
            continue
        pagina, novos = 1, 0
        while True:
            r = encerrados(d, e, pagina)
            for a in lista_de(r):
                if a.get("id") in ids:
                    continue
                ids.add(a.get("id"))
                novos += 1
                anexar("atendimentos.jsonl", json.dumps(campos_seguros(a), ensure_ascii=False))
                nm = sorted(nomes_para_mascarar(a))
                if nm:
                    anexar("PRIVADO_nomes.jsonl", json.dumps({"id": a.get("id"), "n": nm}, ensure_ascii=False))
                tel = telefone_de(a)
                if tel:
                    anexar("PRIVADO_telefones.jsonl", json.dumps({"id": a.get("id"), "telefone": tel}))
            ultima = ultima_pagina(r)
            print(f"  lista {d} a {e}: página {pagina}/{ultima}", flush=True)
            if pagina >= ultima or pagina >= 200:
                break
            pagina += 1
        if e < hoje:
            anexar("lista_ok.txt", chave)
        print(f"[{n}/{len(todas)}] {d} a {e}: {novos} atendimento(s) novo(s)", flush=True)


# ------------------------------------------------------------------ fase: conversas
def baixar_conversa(att_id):
    r = mensagens(att_id)
    msgs, pagina, ultima = list(lista_de(r)), 1, ultima_pagina(r)
    while pagina < min(ultima, PAGINAS_MAX):
        pagina += 1
        msgs += lista_de(mensagens(att_id, pagina))
    return msgs


def fase_conversas():
    ats = {}
    for l in ler_linhas("atendimentos.jsonl"):
        a = json.loads(l)
        ats[a["id"]] = a
    fones = {}
    for l in ler_linhas("PRIVADO_telefones.jsonl"):
        d = json.loads(l)
        fones[d["id"]] = chave_fone(d["telefone"])
    nomes = {}
    for l in ler_linhas("PRIVADO_nomes.jsonl"):
        d = json.loads(l)
        nomes[d["id"]] = set(d["n"])
    feitos = {int(x) for x in ler_linhas("conversas_ok.txt") if x.strip().isdigit()}
    feitos |= {int(x.split("\t")[0]) for x in ler_linhas("falhas.txt") if x.split("\t")[0].isdigit()}  # não repete falhas

    pend = [a for i, a in ats.items() if i not in feitos]
    pend.sort(key=lambda a: str(a.get("created_at") or ""), reverse=True)  # mais novos primeiro
    pend.sort(key=lambda a: 0 if a.get("atendente") else 1)               # com atendente primeiro (estável)
    grupos = defaultdict(list)
    for a in pend:
        grupos[fones.get(a["id"]) or f"id{a['id']}"].append(a["id"])
    chamadas = len(grupos)
    print(f"Conversas a baixar: {len(pend)} atendimentos de {chamadas} contato(s); cerca de "
          f"{chamadas * PAUSA / 3600:.1f} h (se o contato tiver conversa longa, mais).", flush=True)
    if pend:
        avisar(f"Coleta do Chatmix: {len(ats)} atendimentos na lista; {len(pend)} conversas a baixar "
               f"(previsão de {chamadas * PAUSA / 3600:.0f} a {chamadas * PAUSA * 1.4 / 3600:.0f} h). "
               f"Aviso de novo na metade e no fim.")

    resolvidos, sozinhos, marcos = set(), set(), {len(pend) // 2}
    total = len(pend)

    def gravar(i, dele, extra=None):
        reg = {"id": i, "protocol": ats[i].get("protocol"),
               "mensagens": [limpar_msg(m, nomes.get(i, set())) for m in dele]}
        if extra:
            reg.update(extra)
        anexar("conversas.jsonl", json.dumps(reg, ensure_ascii=False))
        anexar("conversas_ok.txt", str(i))
        resolvidos.add(i)

    for n, a in enumerate(pend, 1):
        if a["id"] in resolvidos:
            continue
        chave = fones.get(a["id"]) or f"id{a['id']}"
        grupo = [i for i in grupos[chave] if i not in resolvidos]
        # o atendimento mais novo do contato: a conversa dele costuma trazer o histórico dos outros
        rep = a["id"] if a["id"] in sozinhos else max(grupo, key=lambda i: str(ats[i].get("created_at") or ""))
        try:
            msgs = baixar_conversa(rep)
        except ErroApi as e:
            anexar("falhas.txt", f"{rep}\t{e.codigo}")
            resolvidos.add(rep)
            continue
        tem_id = any(m.get("attendance_id") is not None for m in msgs)
        for i in grupo:
            if tem_id:
                dele = [m for m in msgs if m.get("attendance_id") == i]
            else:
                dele = msgs if i == rep else None
            if dele is None:
                continue
            if not dele:
                if i == rep:
                    gravar(i, [], {"ausente": True})       # a conversa dele não trouxe mensagem com o id dele
                else:
                    sozinhos.add(i)                        # não veio junto: baixa em separado na vez dele
                continue
            gravar(i, dele)
        if n % 25 == 0 or n == total:
            print(f"  {len(resolvidos)}/{total} atendimentos com conversa baixada", flush=True)
        for marco in list(marcos):
            if len(resolvidos) >= marco > 0:
                marcos.discard(marco)
                avisar(f"Coleta do Chatmix: metade pronta ({len(resolvidos)} de {total} conversas).")
    faltam = [i for i in ats if i not in resolvidos and i not in feitos]
    avisar(f"Coleta do Chatmix concluída: {len(ats)} atendimentos dos últimos dias, {len(resolvidos) + len(feitos)} "
           f"com conversa baixada" + (f", {len(faltam)} sem conversa (falhas)" if faltam else "") + ".")
    print("Conversas completas.", flush=True)


def fase_status():
    ats = ler_linhas("atendimentos.jsonl")
    print(f"atendimentos na lista: {len(ats)}; conversas baixadas: {len(ler_linhas('conversas_ok.txt'))}; "
          f"falhas: {len(ler_linhas('falhas.txt'))}")


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else "15"
    if arg == "status":
        fase_status()
        return
    if not arg.isdigit() or not 1 <= int(arg) <= 60:
        raise SystemExit(__doc__)
    trava = open(arquivo("coleta.lock"), "w")
    try:
        fcntl.flock(trava, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Já existe uma coleta rodando. Nada a fazer.")
        return
    try:
        fase_lista(int(arg))
        fase_conversas()
    except ErroApi as e:
        raise SystemExit(f"Chatmix recusou a consulta: {e}")


if __name__ == "__main__":
    main()
