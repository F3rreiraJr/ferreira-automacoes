#!/usr/bin/env python3
"""
Painel web da Ferreira Telecom: uma página só para o dono acompanhar contas a pagar, OS e técnicos, inadimplência,
contratos, atendimento (Chatmix) e a saúde dos agentes.

SÓ LEITURA. Não altera nada no SGP/Chatmix e não envia mensagem a ninguém.
A página tem SÓ contagens, valores, números de OS/protocolo, motivos e nomes de fornecedores e técnicos.
NENHUM CPF, telefone ou endereço de cliente. Única exceção (dono, 30/11/2026): nome e nº do contrato na tabela "OS mais antigas em aberto"
(a seção "os" não vai para o cache e o log só imprime contagens).

Dois modos:
  python3 painel_web.py --gerar [--saida ARQUIVO]   coleta os dados e escreve a página (o cron roda a cada 10 min)
  python3 painel_web.py --servir                    serve a página com usuário e senha (serviço painel-web)

Variáveis: SGP_*, CHATMIX_DOMINIO, CHATMIX_PUBLIC (opcional), RELATORIO_DIR
  PAINEL_SENHA   senha de acesso (obrigatória para --servir, mínimo 10 caracteres)
  PAINEL_USUARIO usuário (padrão: dono)
  PAINEL_PORTA   porta (padrão 8443 com HTTPS, 8080 sem)
  PAINEL_BIND    endereço em que escuta (padrão 0.0.0.0; sem HTTPS o instalador usa só o IP interno da VM)
  PAINEL_CERT / PAINEL_KEY   certificado HTTPS (arquivos .pem). Sem eles, o painel só aceita acesso pela rede local
  PAINEL_CHATMIX=0           não consulta o Chatmix
"""
import base64
import hashlib
import hmac
import html
import json
import os
import ssl
import sys
import threading
import time
import urllib.parse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import comum as c

esc = html.escape
PASTA = os.path.join(os.environ.get("RELATORIO_DIR", "relatorios"), "painel")
ARQ_PAGINA = "index.html"
CACHE = "painel_cache.json"
FAIXAS = ((1, 7, "1 a 7 dias"), (8, 30, "8 a 30 dias"), (31, 60, "31 a 60 dias"), (61, 10 ** 6, "Mais de 60 dias"))


# ============================================================================ coleta
def com_cache(cache, chave, ttl_min, fn):
    item = cache.get(chave)
    agora = c.agora()
    if item:
        try:
            if agora - datetime.fromisoformat(item["em"]) < timedelta(minutes=ttl_min):
                return item["dados"]
        except (KeyError, ValueError):
            pass
    try:
        dados = fn()
    except (Exception, SystemExit):
        if item:
            return item["dados"]  # usa o dado antigo se a consulta nova falhar
        raise
    cache[chave] = {"em": agora.isoformat(timespec="seconds"), "dados": dados}
    return dados


def coletar_contas(hoje):
    import contas_a_pagar_dia as cp
    base, app, token = (os.environ[k] for k in ("SGP_URL", "SGP_APP", "SGP_TOKEN"))
    base = base.rstrip("/")
    ate = hoje + timedelta(days=6)
    pend = [x for x in cp.contas(base, app, token, status=cp.STATUS_PENDENTE, data_vencimento_inicio=hoje.isoformat(),
                                 data_vencimento_fim=ate.isoformat()) if cp.em_aberto(x)]
    por_dia = defaultdict(list)
    for x in pend:
        por_dia[str(x.get("data_vencimento") or "")[:10]].append(x)
    dias = []
    for i in range(7):
        d = hoje + timedelta(days=i)
        lst = por_dia.get(d.isoformat(), [])
        dias.append({"data": d.isoformat(), "rotulo": c.DIAS[d.weekday()][:3].capitalize() + d.strftime(" %d/%m"),
                     "qtd": len(lst), "total": sum(cp.valor(x) for x in lst)})
    lista_hoje = sorted(por_dia.get(hoje.isoformat(), []), key=lambda x: -cp.valor(x))[:8]
    atr = cp.atrasadas_ate(base, app, token, hoje)
    top_atr = sorted(atr, key=lambda x: -cp.valor(x))[:6]
    return {"dias": dias, "hoje": [cp.linha(x)[2:] for x in lista_hoje],
            "atrasadas_qtd": len(atr), "atrasadas_total": sum(cp.valor(x) for x in atr),
            "atrasadas_top": [cp.linha(x)[2:] + cp.atraso(x, hoje) for x in top_atr],
            "semana_total": sum(d["total"] for d in dias)}


def coletar_os(hoje):
    dias_b = int(os.environ.get("DIAS_BACKLOG", "120"))
    aberta = []
    for st in (0, 2, 3):
        aberta += c.lista_os(status=st, data_cadastro_inicio=(hoje - timedelta(days=dias_b)).isoformat(),
                             data_cadastro_fim=hoje.isoformat())
    ext = [o for o in aberta if c.eh_externa(o)]
    agenda = [o for o in c.lista_os(data_agendamento_inicio=hoje.isoformat(), data_agendamento_fim=hoje.isoformat())
              if c.eh_externa(o)]
    fin7 = [o for o in c.lista_os(data_finalizacao_inicio=(hoje - timedelta(days=6)).isoformat(),
                                  data_finalizacao_fim=hoje.isoformat()) if c.eh_externa(o)]

    def idade(o):
        cad = c.dia(o.get("data_cadastro"))
        return max((hoje - cad).days, 0) if cad else 0

    faixas = Counter()
    for o in ext:
        i = idade(o)
        faixas["0 a 2 dias" if i <= 2 else "3 a 7 dias" if i <= 7 else "8 a 30 dias" if i <= 30 else "Mais de 30 dias"] += 1
    antigas = sorted(ext, key=lambda o: -idade(o))[:8]
    fin_hoje = [o for o in fin7 if c.dia(o.get("data_finalizacao")) == hoje]
    tecs = defaultdict(lambda: {"agendadas": 0, "execucao": 0, "fechadas_hoje": 0, "fechadas_7d": 0})
    for o in agenda:
        if c.tecnico(o) and o.get("status_id") != 1:
            tecs[c.tecnico(o)]["agendadas"] += 1
    for o in ext:
        if o.get("status_id") == 2 and c.tecnico(o):
            tecs[c.tecnico(o)]["execucao"] += 1
    for o in fin7:
        if c.tecnico(o):
            tecs[c.tecnico(o)]["fechadas_7d"] += 1
            if c.dia(o.get("data_finalizacao")) == hoje:
                tecs[c.tecnico(o)]["fechadas_hoje"] += 1
    por_dia = Counter(c.dia(o.get("data_finalizacao")) for o in fin7)
    serie = []
    for i in range(6, -1, -1):
        d = hoje - timedelta(days=i)
        serie.append({"rotulo": c.DIAS[d.weekday()][:3].capitalize() + d.strftime(" %d/%m"), "qtd": por_dia.get(d, 0)})
    return {"total": len(ext), "sem_tecnico": sum(1 for o in ext if not c.tecnico(o)),
            "internas": sum(1 for o in aberta if not c.eh_externa(o)),
            "por_status": dict(Counter(c.STATUS_OS.get(o.get("status_id"), "?") for o in ext)),
            "faixas": [{"nome": n, "qtd": faixas.get(n, 0)} for n in ("0 a 2 dias", "3 a 7 dias", "8 a 30 dias", "Mais de 30 dias")],
            "antigas": [{"id": o.get("id"), "prot": o.get("ocorrencia") or "",
                         "cliente": (o.get("cliente") or "não informado").strip()[:40], "contrato": o.get("contrato") or "", "motivo": (o.get("motivo") or "sem motivo")[:60],
                         "idade": idade(o), "estado": c.STATUS_OS.get(o.get("status_id"), "?"),
                         "tecnico": c.tecnico(o) or "sem técnico"} for o in antigas],
            "agendadas_hoje": len(agenda), "fechadas_hoje": len(fin_hoje),
            "tecnicos": [dict(nome=k, **v) for k, v in sorted(tecs.items(), key=lambda kv: (-kv[1]["fechadas_7d"], kv[0]))],
            "serie": serie}


def coletar_inad(hoje):
    janela = int(os.environ.get("JANELA_INADIMPLENCIA_DIAS", "365"))
    venc = c.titulos("abertos", data_vencimento_inicio=(hoje - timedelta(days=janela)).isoformat(),
                     data_vencimento_fim=(hoje - timedelta(days=1)).isoformat())
    prox = c.titulos("abertos", data_vencimento_inicio=hoje.isoformat(), data_vencimento_fim=(hoje + timedelta(days=1)).isoformat())
    faixas = []
    for ini, fim, nome in FAIXAS:
        sel = [t for t in venc if c.dia(t.get("dataVencimento")) and ini <= (hoje - c.dia(t["dataVencimento"])).days <= fim]
        faixas.append({"nome": nome, "qtd": len(sel), "total": sum(c.vtit(t) for t in sel)})
    ciclos = defaultdict(list)
    for t in venc:
        d = c.dia(t.get("dataVencimento"))
        ciclos[d.day if d and d.day in (5, 10, 15, 20, 25, 30) else 0].append(t)
    ciclo_l = [{"nome": ("Dia %d" % k) if k else "Outros dias", "qtd": len(v), "total": sum(c.vtit(t) for t in v)}
               for k, v in sorted(ciclos.items(), key=lambda kv: -sum(c.vtit(t) for t in kv[1]))]
    vencem = {}
    for rot, d in (("hoje", hoje), ("amanha", hoje + timedelta(days=1))):
        sel = [t for t in prox if c.dia(t.get("dataVencimento")) == d]
        vencem[rot] = {"qtd": len(sel), "total": sum(c.vtit(t) for t in sel)}
    return {"total": sum(c.vtit(t) for t in venc), "qtd": len(venc),
            "clientes": len({t.get("clienteContrato") or t.get("clienteCpfcnpj") for t in venc}),
            "faixas": faixas, "ciclos": ciclo_l, "vencem": vencem}


def coletar_contratos(hoje):
    r = c.sgp("/api/ura/listacontrato/")
    lista = r.get("contratos", r) if isinstance(r, dict) else r
    lista = [x for x in lista if isinstance(x, dict)]
    base = Counter(x.get("status") or "(sem status)" for x in lista)
    ontem = hoje - timedelta(days=1)
    ini7 = hoje - timedelta(days=7)

    def conta(campo, status=None, de=ontem, ate=ontem):
        return sum(1 for x in lista if c.dia(x.get(campo)) and de <= c.dia(x[campo]) <= ate
                   and (status is None or x.get("status") == status))
    ev = lambda de, ate: {"novos": conta("data_cadastro", None, de, ate), "cancelados": conta("data_status", "Cancelado", de, ate),
                          "suspensos": conta("data_status", "Suspenso", de, ate), "ativados": conta("data_status", "Ativo", de, ate)}
    return {"base": [{"nome": k, "qtd": v} for k, v in base.most_common()], "total": len(lista),
            "ontem": ev(ontem, ontem), "sete_dias": ev(ini7, ontem)}


def coletar_chatmix_fila():
    import auditoria_chatmix as a
    fila = a.fila_agora(os.environ["CHATMIX_DOMINIO"].rstrip("/"), os.environ["CHATMIX_PUBLIC"])
    return {"aguardando": fila.get("waiting"), "automacao": fila.get("automation"), "andamento": fila.get("progress")}


def resumir_dia(atend):
    """Resumo de um dia de atendimentos encerrados: por atendente (quantidade, tempo, notas) e assuntos. Sem dados de cliente."""
    import auditoria_chatmix as a
    por, assuntos = {}, Counter()
    for x in atend:
        q, m = a.nome_atendente(x), a.minutos(x)
        p = por.setdefault(q, {"qtd": 0, "soma": 0.0, "n": 0, "nsum": 0.0, "nn": 0})
        p["qtd"] += 1
        if m is not None:
            p["soma"] += m
            p["n"] += 1
        for s in x.get("satisfaction_surveys") or []:
            v = s.get("satisfaction")
            if isinstance(v, (int, float)):
                p["nsum"] += v
                p["nn"] += 1
        for cl in x.get("classifications") or []:
            assuntos[cl.get("name") or "Sem nome"] += 1
    return {"total": len(atend), "por": por, "assuntos": assuntos.most_common(6)}


def atualizar_chatmix(cache, agora, hoje):
    """Guarda, dia a dia, os atendimentos encerrados dos últimos 7 dias. Por rodada busca no máximo o dia de hoje
    (a cada 20 min) e UM dia que falta, para respeitar o limite de 2 consultas por minuto do Chatmix."""
    import auditoria_chatmix as a
    base, token = os.environ["CHATMIX_DOMINIO"].rstrip("/"), os.environ["CHATMIX_PUBLIC"]
    dias = cache.setdefault("cm_dias", {})
    for k in [k for k in dias if (hoje - datetime.fromisoformat(k).date()).days > 9]:
        dias.pop(k)
    falha = cache.get("cm_falha")
    if agora.hour < 8 or (falha and agora - datetime.fromisoformat(falha) < timedelta(minutes=30)):
        return  # antes das 8h os relatórios das 7h usam o limite do Chatmix; depois de uma falha espera um pouco

    def buscar(dia):
        dias[dia.isoformat()] = dict(resumir_dia(a.buscar_encerrados(base, token, dia.isoformat())),
                                     em=agora.isoformat(timespec="seconds"))

    try:
        h = dias.get(hoje.isoformat())
        if not h or agora - datetime.fromisoformat(h["em"]) >= timedelta(minutes=20):
            buscar(hoje)
        ult = cache.get("cm_backfill")
        if not ult or agora - datetime.fromisoformat(ult) >= timedelta(minutes=10):  # com atualização de 1 min não estoura o limite
            for i in range(1, 7):  # ontem, anteontem... só 1 por rodada
                dia = hoje - timedelta(days=i)
                item = dias.get(dia.isoformat())
                if not item or item["em"][:10] == dia.isoformat():  # não tem, ou foi pego antes do fim do dia
                    buscar(dia)
                    cache["cm_backfill"] = agora.isoformat(timespec="seconds")
                    break
        cache.pop("cm_falha", None)
    except (Exception, SystemExit) as e:
        cache["cm_falha"] = agora.isoformat(timespec="seconds")
        print(f"Chatmix (atendimentos por dia) falhou: {type(e).__name__}", file=sys.stderr)


def montar_chatmix(cache, hoje):
    dias = cache.get("cm_dias") or {}
    serie, tem = [], 0
    nomes = defaultdict(lambda: {"hoje": 0, "qtd7": 0, "soma": 0.0, "n": 0, "nsum": 0.0, "nn": 0})
    assuntos = Counter()
    for i in range(6, -1, -1):
        dia = hoje - timedelta(days=i)
        item = dias.get(dia.isoformat())
        serie.append({"rotulo": c.DIAS[dia.weekday()][:3].capitalize() + dia.strftime(" %d/%m"),
                      "qtd": item["total"] if item else 0, "tem": bool(item)})
        if not item:
            continue
        tem += 1
        for q, p in item["por"].items():
            x = nomes[q]
            x["qtd7"] += p["qtd"]
            x["soma"] += p["soma"]
            x["n"] += p["n"]
            x["nsum"] += p["nsum"]
            x["nn"] += p["nn"]
            if dia == hoje:
                x["hoje"] += p["qtd"]
        for nome, qtd in item.get("assuntos", []):
            assuntos[nome] += qtd
    if not tem:
        return None
    h = dias.get(hoje.isoformat())
    atend = [{"nome": q, "hoje": x["hoje"], "qtd7": x["qtd7"], "media": x["soma"] / x["n"] if x["n"] else None,
              "nota": x["nsum"] / x["nn"] if x["nn"] else None, "n_notas": x["nn"]} for q, x in nomes.items()]
    atend.sort(key=lambda x: (x["nome"].startswith("Sem atendente"), -x["qtd7"], x["nome"]))
    return {"serie": serie, "dias_com_dados": tem, "atendentes": atend, "assuntos": assuntos.most_common(6),
            "hoje_total": h["total"] if h else None, "hoje_em": h["em"][11:16] if h else None}


def coletar_saude(agora):
    import sentinela as s
    problemas = s.checar_servico() + s.checar_disco() + s.checar_memoria() + s.checar_sgp()
    pasta = os.environ.get("LOG_DIR", "/var/log")
    rel = []
    for arq, nome, (h, m) in s.RELATORIOS:
        previsto = agora.replace(hour=h, minute=m, second=0, microsecond=0)
        status, quando = "ok", None
        try:
            mod = datetime.fromtimestamp(os.path.getmtime(os.path.join(pasta, arq)), agora.tzinfo)
            quando = mod.strftime("%d/%m %H:%M")
            if agora >= previsto + timedelta(minutes=40) and mod < previsto - timedelta(minutes=5):
                status = "nao_rodou"
            else:
                with open(os.path.join(pasta, arq), encoding="utf-8", errors="ignore") as f:
                    final = "\n".join(l for l in f.read()[-3000:].splitlines() if "duplicado" not in l.lower())
                    if s.PADRAO_ERRO.search(final):  # recusa "duplicado" é temporária: o relatório tenta de novo
                        status = "erro"
        except OSError:
            status = "sem_log"
        rel.append({"nome": nome, "hora": "%02d:%02d" % (h, m), "ultimo": quando, "status": status})
    mem = None
    try:
        mi = dict(l.split(":", 1) for l in open("/proc/meminfo").read().splitlines())
        mem = round(100 * (1 - int(mi["MemAvailable"].split()[0]) / int(mi["MemTotal"].split()[0])))
    except (OSError, KeyError, ValueError):
        pass
    import shutil
    try:
        u = shutil.disk_usage("/")
        disco = round(100 * u.used / u.total)
    except OSError:
        disco = None
    return {"problemas": [t for _, t in problemas], "relatorios": rel, "memoria_pct": mem, "disco_pct": disco}


INICIO_FROTA = datetime(2026, 1, 1).date()   # o histórico do ano começa aqui
INICIO_KM_REAL = datetime(2026, 12, 1).date()  # a partir daqui o km do rastreador alimenta o km/l do Abastecimento


def coletar_frota(cache, hoje, agora):
    """Rastreadores (Mobiltracker): último sinal e km por dia desde 01/01. Dias passados ficam guardados (cache); só hoje é refeito.
    O histórico antigo é buscado aos poucos (até 8 consultas por rodada, 10 dias cada), do mais recente para o mais antigo."""
    import mobiltracker as mt
    fr = cache.setdefault("frota_km", {})
    falhas = cache.setdefault("frota_falhas", {})
    lista = mt.rastreadores()
    nome_de = {f"{cc}|{tt}": mt.nome_veiculo(nn) for (cc, tt), nn in lista.items()}
    consultas = 0
    veic, hist = [], {}
    for (conta, tid), nome in sorted(lista.items(), key=lambda x: mt.nome_veiculo(x[1])):
        n = mt.nome_veiculo(nome)
        v = {"nome": n, "sinal_h": None, "dias": [], "km_ok": True}
        try:
            t = mt.ultima_posicao_em(tid, conta)
            v["sinal_h"] = (datetime.now(timezone.utc) - datetime.fromisoformat(t.replace("Z", "+00:00"))).total_seconds() / 3600
        except Exception as e:
            print(f"Frota: sem posição de um rastreador ({type(e).__name__})", file=sys.stderr)
        pref = f"{conta}|{tid}|"
        # hoje (sempre refeito)
        try:
            hist.setdefault(n, {})[hoje.isoformat()] = round(mt.km_do_dia(tid, hoje, conta)[0], 1)
        except Exception as e:
            v["km_ok"] = False
            print(f"Frota: km de hoje indisponível ({type(e).__name__})", file=sys.stderr)
        # dias que faltam, do mais recente para o mais antigo
        faltam, d = [], hoje - timedelta(days=1)
        while d >= INICIO_FROTA:
            if pref + d.isoformat() not in fr and falhas.get(pref + d.isoformat(), 0) < 3:
                faltam.append(d)
            d -= timedelta(days=1)
        while faltam and consultas < 8:
            bloco = faltam[:10]
            faltam = faltam[10:]
            d1, d0 = bloco[0], bloco[-1]
            consultas += 1
            try:
                for k_, km_ in mt.km_por_dias(tid, d0, d1, conta).items():
                    fr[pref + k_] = km_
            except Exception as e:
                v["km_ok"] = False
                for dd in bloco:
                    falhas[pref + dd.isoformat()] = falhas.get(pref + dd.isoformat(), 0) + 1
                print(f"Frota: histórico indisponível ({type(e).__name__})", file=sys.stderr)
        for k_, km_ in fr.items():
            if k_.startswith(pref):
                hist.setdefault(n, {})[k_[len(pref):]] = km_
        for i in range(6, -1, -1):
            v["dias"].append(hist.get(n, {}).get((hoje - timedelta(days=i)).isoformat()))
        veic.append(v)
    meses = {}
    for n, dias in hist.items():
        for k_, km_ in dias.items():
            if k_ >= INICIO_KM_REAL.isoformat():
                m_ = meses.setdefault(k_[:7], {})
                m_[n] = m_.get(n, 0) + km_
    return {"veiculos": veic, "datas": [(hoje - timedelta(days=i)).isoformat() for i in range(6, -1, -1)], "meses": meses,
            "hist": hist, "hoje": hoje.isoformat(), "carregando": consultas >= 8}


def coletar_tudo():
    agora, hoje = c.agora(), c.hoje()
    cache = c.carregar_estado(CACHE)
    d = {"gerado_em": agora.strftime("%d/%m/%Y %H:%M"), "hoje": hoje.isoformat(),
         "dia_semana": c.DIAS[hoje.weekday()], "secoes_com_erro": []}

    def secao(nome, fn):
        try:
            d[nome] = fn()
        except (Exception, SystemExit) as e:
            d[nome] = None
            d["secoes_com_erro"].append(nome)
            print(f"Seção {nome} falhou: {type(e).__name__}", file=sys.stderr)

    secao("contas", lambda: coletar_contas(hoje))
    secao("os", lambda: coletar_os(hoje))
    secao("inad", lambda: com_cache(cache, "inad", 60, lambda: coletar_inad(hoje)))
    secao("contratos", lambda: com_cache(cache, "contratos", 120, lambda: coletar_contratos(hoje)))
    try:
        import mobiltracker as _mt
        if _mt.contas_com_chave():
            secao("frota", lambda: coletar_frota(cache, hoje, agora))
    except ImportError:
        pass
    if os.environ.get("PAINEL_CHATMIX") != "0" and os.environ.get("CHATMIX_DOMINIO") and os.environ.get("CHATMIX_PUBLIC"):
        secao("fila", lambda: com_cache(cache, "fila", 2, coletar_chatmix_fila))
        atualizar_chatmix(cache, agora, hoje)
        d["chatmix"] = montar_chatmix(cache, hoje)
    secao("saude", lambda: coletar_saude(agora))
    try:
        c.salvar_estado(CACHE, cache)
    except OSError as e:
        print(f"Não consegui salvar o cache: {type(e).__name__}", file=sys.stderr)
    return d


# ============================================================================ página
CSS = """
:root{--bg:#eef2f6;--card:#fff;--fg:#14212b;--muted:#5a6b79;--line:#dde4ea;--accent:#2e5f9e;--accent2:#e3edf8;
--good:#17794a;--warn:#a85f00;--crit:#b3261e;--goodbg:#e2f4ea;--warnbg:#fbeed6;--critbg:#fbe3e0;--infobg:#e3edf8;--bar:#2e5f9e;--barbg:#e6ecf2}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){--bg:#0d1319;--card:#151f28;--fg:#e5edf2;--muted:#8fa2b0;
--line:#243442;--accent:#6aa3e6;--accent2:#172a40;--good:#4cc38a;--warn:#e3a840;--crit:#ff8a80;--goodbg:#10301f;--warnbg:#3a2a0b;--critbg:#3d1714;
--infobg:#172a40;--bar:#5b9be0;--barbg:#20303d;color-scheme:dark}}
:root[data-theme="dark"]{--bg:#0d1319;--card:#151f28;--fg:#e5edf2;--muted:#8fa2b0;--line:#243442;--accent:#6aa3e6;--accent2:#172a40;
--good:#4cc38a;--warn:#e3a840;--crit:#ff8a80;--goodbg:#10301f;--warnbg:#3a2a0b;--critbg:#3d1714;--infobg:#172a40;--bar:#5b9be0;--barbg:#20303d;color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
padding-block:16px 48px;padding-left:max(16px,env(safe-area-inset-left,0px));padding-right:max(16px,env(safe-area-inset-right,0px))}
.wrap{max-width:1240px;margin:0 auto}
.top{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px 24px;margin-bottom:12px}
.brand{display:flex;align-items:center;gap:16px;min-width:0}
.logo{background:#fff;border-radius:10px;padding:6px 12px;display:flex;border:1px solid var(--line)}
.logo img{height:46px;width:auto;display:block}
h1{font-size:21px;margin:0;letter-spacing:-.01em;text-wrap:balance}
.sub{color:var(--muted);font-size:13px;margin-top:2px}
.pill{display:inline-flex;align-items:center;gap:6px;border-radius:999px;padding:5px 12px;font-size:13px;font-weight:600;white-space:nowrap}
.pill i{width:8px;height:8px;border-radius:50%;background:currentColor;display:inline-block}
.ok{background:var(--goodbg);color:var(--good)}.bad{background:var(--critbg);color:var(--crit)}.att{background:var(--warnbg);color:var(--warn)}.inf{background:var(--infobg);color:var(--accent)}
nav{position:sticky;top:env(safe-area-inset-top,0px);z-index:5;background:var(--bg);display:flex;flex-wrap:wrap;gap:6px;padding:8px 0 10px;margin-bottom:6px;border-bottom:1px solid var(--line)}
nav a{color:var(--fg);text-decoration:none;font-size:13px;font-weight:600;padding:6px 12px;border-radius:999px;background:var(--card);border:1px solid var(--line)}
nav a:hover,nav a:focus-visible{border-color:var(--accent);color:var(--accent);outline:none}
.grupo{font-size:13px;text-transform:uppercase;letter-spacing:.08em;color:var(--muted);font-weight:700;margin:26px 0 10px;display:flex;align-items:center;gap:12px;scroll-margin-top:64px}
.grupo::after{content:"";flex:1;height:1px;background:var(--line)}
.atencao{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 16px;margin:12px 0}
.atencao h2{margin:0 0 6px;font-size:14px}
.at{display:flex;gap:10px;align-items:baseline;padding:4px 0;font-size:14px;color:var(--fg);text-decoration:none}
.at i{width:9px;height:9px;border-radius:50%;flex:none;transform:translateY(0)}
.at-bad i{background:var(--crit)}.at-att i{background:var(--warn)}.at-inf i{background:var(--accent)}.at-ok i{background:var(--good)}
.at:hover span{text-decoration:underline}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;min-width:0;color:var(--fg);text-decoration:none;display:block}
.kpi:hover,.kpi:focus-visible{border-color:var(--accent);outline:none}
.kpi span{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.05em;display:block}
.kpi b{display:block;font-size:24px;letter-spacing:-.02em;font-variant-numeric:tabular-nums;line-height:1.25;margin:2px 0}
.kpi small{font-size:12px;color:var(--muted);display:block}
.kpi.k-crit b{color:var(--crit)}.kpi.k-warn b{color:var(--warn)}.kpi.k-good b{color:var(--good)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,420px),1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px 18px;min-width:0}
.card.wide{grid-column:1/-1}
.card h2{font-size:15px;margin:0 0 2px}.card .dica{color:var(--muted);font-size:13px;margin:0 0 12px}
.duas{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,380px),1fr));gap:4px 28px}
h3{font-size:12px;margin:16px 0 6px;color:var(--muted);font-weight:700;text-transform:uppercase;letter-spacing:.06em}
.big{font-size:28px;font-weight:700;font-variant-numeric:tabular-nums;letter-spacing:-.02em;line-height:1.2}
.stats{display:flex;flex-wrap:wrap;gap:8px 28px;margin:6px 0 4px}
.stats div{min-width:0}.stats b{display:block;font-size:26px;font-variant-numeric:tabular-nums;letter-spacing:-.02em;line-height:1.2}
.stats span{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.05em}
.row{display:flex;justify-content:space-between;gap:12px;padding:6px 0;border-bottom:1px solid var(--line);font-variant-numeric:tabular-nums;font-size:14px}
.row:last-child{border-bottom:0}.row span:first-child{min-width:0;overflow-wrap:anywhere}.row span:nth-child(2){white-space:nowrap;color:var(--muted)}
.bar{display:grid;grid-template-columns:minmax(96px,150px) 1fr auto;gap:10px;align-items:center;padding:3px 0;font-size:13px;font-variant-numeric:tabular-nums}
.bar .t{background:var(--barbg);border-radius:3px;height:12px;overflow:hidden}.bar .t i{display:block;height:100%;background:var(--bar);border-radius:3px}
.bar .v{color:var(--muted);white-space:nowrap}
.cols{display:flex;align-items:flex-end;gap:6px;height:112px;margin:6px 0 4px}
.cols div{flex:1;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;height:100%;min-width:0}
.cols i{display:block;width:100%;background:var(--bar);border-radius:3px 3px 0 0;min-height:2px}
.cols i.vazio{background:var(--barbg)}
.cols em{font-style:normal;font-size:11px;color:var(--muted);margin-bottom:3px;font-variant-numeric:tabular-nums}
.lab{display:flex;gap:6px}.lab span{flex:1;text-align:center;font-size:11px;color:var(--muted);min-width:0}
.tw{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:13px;font-variant-numeric:tabular-nums}
th{font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);text-align:left;font-weight:600;padding:4px 12px 6px 0}
td{padding:7px 12px 7px 0;border-top:1px solid var(--line);vertical-align:top}td.n,th.n{text-align:right}th:last-child,td:last-child{padding-right:0}
tr.mut td{color:var(--muted)}
.err{color:var(--crit);font-size:13px;margin:6px 0}.mut{color:var(--muted);font-size:13px}
footer{margin-top:28px;color:var(--muted);font-size:12px;text-align:center}
@media (max-width:480px){.bar{grid-template-columns:96px 1fr auto}.logo img{height:38px}}

nav{gap:8px}
nav a{padding:9px 18px;font-size:14px;cursor:pointer}
.aba{display:none}
.aba:target,.aba:has(.mes:target){display:block}
.wrap:not(:has(.aba:target)):not(:has(.mes:target)) #resumo{display:block}
.aba,.mes{scroll-margin-top:64px}
nav a.on,.wrap:not(:has(.aba:target)):not(:has(.mes:target)) nav a[href="#resumo"],
.wrap:has(#financeiro:target) nav a[href="#financeiro"],.wrap:has(#operacao:target) nav a[href="#operacao"],
.wrap:has(#atendimento:target) nav a[href="#atendimento"],.wrap:has(#frota:target) nav a[href="#frota"],.wrap:has(#frota .mes:target) nav a[href="#frota"],.wrap:has(#sistema:target) nav a[href="#sistema"],
.wrap:has(#abastecimento:target) nav a[href="#abastecimento"],.wrap:has(#abastecimento .mes:target) nav a[href="#abastecimento"]
{background:var(--accent);border-color:var(--accent);color:#fff}
.aba>.grupo:first-child{margin-top:14px}
.subtabs{display:flex;flex-wrap:wrap;gap:6px;margin:4px 0 14px}
.subtabs a{text-decoration:none;font:inherit;font-size:13px;font-weight:600;color:var(--fg);background:var(--card);border:1px solid var(--line);border-radius:999px;padding:7px 14px;cursor:pointer}
.subtabs a:hover,.subtabs a:focus-visible{border-color:var(--accent);color:var(--accent);outline:none}
.subtabs a.on{background:var(--accent);border-color:var(--accent);color:#fff}
.mes{display:none}
.mes:target,.aba:not(:has(.mes:target)) .mes.padrao{display:block}
.mes{margin-bottom:12px}
.vtot{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,230px),1fr));gap:10px;margin:8px 0 4px}
.vtot div{background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:10px 14px}
.vtot b{display:block;font-size:20px;font-variant-numeric:tabular-nums;letter-spacing:-.02em}
.vtot span{font-size:12px;color:var(--muted)}
.stats small{display:block;margin-top:2px}
.bar .v{min-width:120px;text-align:right}
.delta{font-size:12px;font-weight:600}.delta.up{color:var(--crit)}.delta.down{color:var(--good)}
.ctl{display:flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:13px;color:var(--muted)}
.ctl select,.ctl button{font:inherit;font-size:13px;font-weight:600;color:var(--fg);background:var(--card);border:1px solid var(--line);border-radius:999px;padding:6px 12px;cursor:pointer}
.ctl button:hover,.ctl select:hover,.ctl button:focus-visible,.ctl select:focus-visible{border-color:var(--accent);color:var(--accent);outline:none}
.ctl a.sair{font-size:13px;font-weight:600;color:var(--muted);text-decoration:none;padding:6px 10px;border-radius:999px}
.ctl a.sair:hover{color:var(--crit)}
.ctl button[disabled]{opacity:.6;cursor:wait}
.dir{display:flex;flex-direction:column;align-items:flex-end;gap:8px}
@media (max-width:640px){.dir{align-items:flex-start}}
@media (max-width:480px){nav a{padding:8px 13px;font-size:13px}}
"""

try:
    import painel_logo
    LOGO = ('<span class="logo"><img src="data:image/png;base64,%s" width="%d" height="%d" alt="Ferreira Telecom"></span>'
            % (painel_logo.LOGO_PNG_BASE64, painel_logo.LOGO_LARGURA, painel_logo.LOGO_ALTURA))
except Exception:  # sem o arquivo da logo o painel funciona do mesmo jeito
    LOGO = ""


def brl(v):
    return c.brl(v or 0)


def barras(itens, chave_val="qtd", fmt=None):
    mx = max([i.get(chave_val, 0) or 0 for i in itens] + [1])
    out = []
    for i in itens:
        v = i.get(chave_val, 0) or 0
        pct = max(2, round(100 * v / mx)) if v else 0
        out.append('<div class="bar"><span>%s</span><div class="t"><i style="width:%d%%"></i></div><span class="v">%s</span></div>'
                   % (esc(str(i["nome"])), pct, esc(fmt(i) if fmt else str(v))))
    return "".join(out)


def colunas(itens, chave, rotulo_val):
    mx = max([i[chave] for i in itens] + [1])
    cols = "".join('<div><em>%s</em><i class="%s" style="height:%d%%"></i></div>'
                   % (esc(rotulo_val(i)), "" if i.get("tem", True) else "vazio", round(100 * i[chave] / mx) if i[chave] else 0)
                   for i in itens)
    labs = "".join("<span>%s</span>" % esc(i["rotulo"].split(" ")[0]) for i in itens)
    return '<div class="cols">%s</div><div class="lab">%s</div>' % (cols, labs)


def linhas(lst):
    return "".join('<div class="row"><span>%s</span></div>' % esc(x) for x in lst) or '<p class="mut">Nada por aqui.</p>'


def cartao(titulo, dica, corpo, dado, larga=False, ident=""):
    if dado is None:
        corpo = '<p class="err">Não consegui carregar esta parte agora. Tento de novo na próxima atualização.</p>'
    return '<section class="card%s"%s><h2>%s</h2><p class="dica">%s</p>%s</section>' % (
        " wide" if larga else "", (' id="%s"' % ident) if ident else "", esc(titulo), esc(dica), corpo)


def minutos_txt(m):
    return "-" if m is None else ("%d min" % round(m) if m < 60 else "%dh%02d" % (m // 60, round(m) % 60))


def atencoes(d):
    L = []
    ct, osd, fila, sd, ctr = d.get("contas"), d.get("os"), d.get("fila"), d.get("saude"), d.get("contratos")
    if sd:
        for r in sd["relatorios"]:
            if r["status"] in ("erro", "nao_rodou"):
                L.append(("bad", "Relatório %s: %s" % (r["nome"], "com erro no log" if r["status"] == "erro" else "não rodou hoje"), "#sistema"))
        for p in sd["problemas"]:
            L.append(("bad", p, "#sistema"))
    if osd:
        if osd["sem_tecnico"]:
            L.append(("att", "%d OS externas abertas sem técnico" % osd["sem_tecnico"], "#operacao"))
        velhas = sum(f["qtd"] for f in osd["faixas"] if f["nome"].startswith("Mais de 30"))
        if velhas:
            L.append(("att", "%d OS externas abertas há mais de 30 dias" % velhas, "#operacao"))
    if ct:
        if ct["dias"][0]["qtd"]:
            L.append(("inf", "%d contas a pagar hoje, total %s" % (ct["dias"][0]["qtd"], brl(ct["dias"][0]["total"])), "#financeiro"))
        if ct["atrasadas_qtd"]:
            L.append(("att", "%d contas a pagar atrasadas, total %s" % (ct["atrasadas_qtd"], brl(ct["atrasadas_total"])), "#financeiro"))
    if fila and (fila.get("aguardando") or 0) >= 10:
        L.append(("att", "%s clientes aguardando atendente no Chatmix" % fila["aguardando"], "#atendimento"))
    if not L:
        L.append(("ok", "Nada precisa de atenção agora.", "#resumo"))
    return L


MESES_PT = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]


def _km_cols(ab, mes, veic, real=None, litros=0):
    if real is not None and litros:
        return '<td class="n">%d km <small class="mut">(rastreador)</small></td><td class="n">%s</td></tr>' % (round(real), ("%.1f" % (real / litros)).replace(".", ","))
    k = getattr(ab, "KM", {}).get((mes, veic))
    if not k:
        return '<td class="n">-</td><td class="n">-</td></tr>'
    km = k[1] - k[0]
    return '<td class="n">%d km</td><td class="n">%s</td></tr>' % (km, ("%.1f" % (km / k[2])).replace(".", ",") if k[2] else "-")


MESES_CURTO = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"]


def _num(v, casas=1):
    return (("%." + str(casas) + "f") % v).replace(".", ",")


def aba_abastecimento(frota_mes=None):
    """Aba Abastecimento (só Telecom): visão do ano + um painel por mês, escolhido nos botões."""
    try:
        import abastecimento_dados as ab
    except ImportError:
        return '<p class="mut">Sem dados de abastecimento nesta instalação.</p>'
    linhas_t = [l for l in ab.LINHAS if l[1] == "Telecom"]
    if not linhas_t:
        return '<p class="mut">Sem dados de abastecimento nesta instalação.</p>'
    meses = sorted({l[0] for l in linhas_t})
    tot_mes = {m: sum(l[6] for l in linhas_t if l[0] == m) for m in meses}

    # ---- visão do ano
    ano = meses[-1][:4]
    tr_, tl_, tn_ = sum(l[6] for l in linhas_t), sum(l[5] for l in linhas_t), sum(l[4] for l in linhas_t)
    por_v = {}
    for l in linhas_t:
        por_v[l[2]] = por_v.get(l[2], 0) + l[6]
    itens_m = [{"rotulo": MESES_CURTO[int(m[5:]) - 1], "total": tot_mes[m]} for m in meses]
    barras_v = barras([{"nome": v, "total": t} for v, t in sorted(por_v.items(), key=lambda x: -x[1])], "total",
                      lambda i: "%s (%d%%)" % (brl(i["total"]), round(100 * i["total"] / tr_) if tr_ else 0))
    visao = ('<div class="stats"><div><b>%s</b><span>Total no ano</span></div><div><b>%s L</b><span>Litros</span></div>'
             '<div><b>%d</b><span>Abastecimentos</span></div><div><b>%s</b><span>Média por mês</span></div></div>'
             '<h3>Gasto por mês</h3>%s<h3>Gasto por veículo no ano</h3>%s'
             % (esc(brl(tr_)), ("%.0f" % tl_), tn_, esc(brl(tr_ / len(meses))),
                colunas(itens_m, "total", lambda i: ("%.0f" % i["total"]) if i["total"] else ""), barras_v))
    paineis = ('<div class="mes" id="mes-ano"><section class="card wide"><h2>Visão de %s</h2>'
               '<p class="dica">Resumo de todos os meses. Escolha um mês nos botões acima para ver o detalhe.</p>%s</section></div>'
               % (esc(ano), visao))
    botoes = ['<a href="#mes-ano">Visão geral</a>']; destaque = ["#abastecimento:has(#mes-ano:target) .subtabs a[href=\"#mes-ano\"]"]

    for i, m in enumerate(meses):
        tl = sorted((l for l in linhas_t if l[0] == m), key=lambda l: -l[6])
        tot_l, tot_r, tot_n = sum(l[5] for l in tl), tot_mes[m], sum(l[4] for l in tl)
        delta = ""
        if i > 0 and tot_mes[meses[i - 1]]:
            dv = 100 * (tot_r - tot_mes[meses[i - 1]]) / tot_mes[meses[i - 1]]
            delta = '<small class="delta %s">%s%d%% vs mês anterior</small>' % ("up" if dv > 0 else "down", "+" if dv > 0 else "", round(dv))
        trs = ""
        for l in tl:
            trs += ('<tr><td>%s</td><td>%s</td><td class="n">%d</td><td class="n">%s L</td><td class="n">%s</td><td class="n">%s</td>'
                    % (esc(l[2]), esc(l[3]), l[4], _num(l[5]), esc(brl(l[6])), esc(brl(l[6] / l[5]) if l[5] else "-")) + _km_cols(ab, m, l[2], (frota_mes or {}).get(m, {}).get(l[2]), l[5]))
        trs += ('<tr class="mut"><td colspan="2"><b>Total</b></td><td class="n">%d</td><td class="n">%s L</td><td class="n">%s</td><td></td><td></td><td></td></tr>'
                % (tot_n, _num(tot_l), esc(brl(tot_r))))
        obs = "".join('<p class="mut">%s</p>' % esc(o) for (mm, e), o in ab.OBS.items() if mm == m and e == "Telecom")
        if (frota_mes or {}).get(m):
            obs += '<p class="mut">Km do rastreador (Mobiltracker). Km/l = km rodados no mês ÷ litros abastecidos no mês: é aproximado, porque o tanque pode começar e terminar o mês com níveis diferentes.</p>'
        barras_m = barras([{"nome": l[2], "total": l[6]} for l in tl], "total",
                          lambda x: "%s (%d%%)" % (brl(x["total"]), round(100 * x["total"] / tot_r) if tot_r else 0))
        corpo = ('<div class="stats"><div><b>%s</b><span>Total do mês</span>%s</div><div><b>%s L</b><span>Litros</span></div>'
                 '<div><b>%d</b><span>Abastecimentos</span></div></div>'
                 '<h3>Quanto cada veículo gastou</h3>%s'
                 '<h3>Detalhe por veículo</h3><div class="tw"><table><tr><th>Veículo</th><th>Combustível</th><th class="n">Vezes</th><th class="n">Litros</th>'
                 '<th class="n">Valor</th><th class="n">R$/litro</th><th class="n">Km rodados</th><th class="n">Km/l (estim.)</th></tr>%s</table></div>%s'
                 % (esc(brl(tot_r)), delta, ("%.0f" % tot_l), tot_n, barras_m, trs, obs))
        paineis += ('<div class="mes%s" id="mes-%s"><section class="card wide"><h2>%s de %s</h2><p class="dica">Combustível por veículo, lido das notas e fotos do Drive (posição em %s).</p>%s</section></div>'
                    % (" padrao" if m == meses[-1] else "", m, esc(MESES_PT[int(m[5:]) - 1].capitalize()), m[:4], esc(ab.ATUALIZADO), corpo))
        botoes.append('<a href="#mes-%s"%s>%s</a>' % (m, ' class="padrao"' if m == meses[-1] else "", MESES_CURTO[int(m[5:]) - 1]))
        destaque.append('#abastecimento:has(#mes-%s:target) .subtabs a[href="#mes-%s"]' % (m, m))
    destaque.append('#abastecimento:not(:has(.mes:target)) .subtabs a.padrao')
    css = "<style>%s{background:var(--accent);border-color:var(--accent);color:#fff}</style>" % ",".join(destaque)
    return css + '<div class="subtabs">%s</div>%s' % ("".join(botoes), paineis)


JS = """
(function(){
var d=document.documentElement;d.className+=' js';
function g(k){try{return localStorage.getItem(k)}catch(e){return null}}
function s(k,v){try{localStorage.setItem(k,v)}catch(e){}}
var min=parseInt(document.body.getAttribute('data-min'),10);if(!(min>0))min=10;
var sel=document.getElementById('intv'),bt=document.getElementById('agora'),msg=document.getElementById('msgctl');
if(sel)sel.value=String(min);
function post(u){return fetch(u,{method:'POST',headers:{'X-Painel':'1'},credentials:'same-origin'})}
if(sel)sel.addEventListener('change',function(){msg.textContent='Salvando...';post('/intervalo?min='+sel.value).then(function(r){if(!r.ok)throw 0;location.reload()}).catch(function(){msg.textContent='Não consegui salvar.'})});
if(bt)bt.addEventListener('click',function(){bt.disabled=true;msg.textContent='Atualizando...';post('/atualizar').then(function(r){if(!r.ok)throw 0;location.reload()}).catch(function(){bt.disabled=false;msg.textContent='Não consegui atualizar agora.'})});
setTimeout(function(){location.reload()},min*60000);
})();
"""


import base64 as _b64, hashlib as _hl
HASH_JS = _b64.b64encode(_hl.sha256(JS.encode("utf-8")).digest()).decode()


MESES_FROTA = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"]
DIA_SEM = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]


def _km(v, casas=0):
    return "-" if v is None else ("%." + str(casas) + "f") % v


def _pill_sinal(h):
    if h is None:
        return "-"
    if h < 0.5:
        return '<span class="pill ok">agora</span>'
    return '<span class="pill %s">há %s</span>' % ("att" if h < 24 else "bad", ("%.1f h" % h) if h < 48 else ("%d dias" % round(h / 24)))


def frota_html(fr):
    """Aba Frota: Dia, Semana, Mês (um painel por mês) e Ano. Tudo em CSS (links #f-...), sem script."""
    from datetime import date as _date
    hist, hoje = fr["hist"], _date.fromisoformat(fr["hoje"])
    veics = fr["veiculos"]
    nomes = [v["nome"] for v in veics]
    sinal = {v["nome"]: v["sinal_h"] for v in veics}

    def km(n, d):
        return hist.get(n, {}).get(d.isoformat())

    def soma(n, d0, d1):
        ks = [x for x in (km(n, d0 + timedelta(days=i)) for i in range((d1 - d0).days + 1)) if x is not None]
        return (sum(ks) if ks else None), len(ks)

    def total(d0, d1):
        return sum((soma(n, d0, d1)[0] or 0) for n in nomes)

    def painel(ident, titulo, dica, corpo, padrao=False):
        return ('<div class="mes%s" id="%s"><section class="card wide"><h2>%s</h2><p class="dica">%s</p>%s</section></div>'
                % (" padrao" if padrao else "", ident, esc(titulo), esc(dica), corpo))

    def stats(*itens):
        return '<div class="stats">%s</div>' % "".join('<div><b>%s</b><span>%s</span></div>' % (esc(a), esc(b)) for a, b in itens)

    ontem = hoje - timedelta(days=1)
    painéis = ""
    # ---- Dia
    trs = ""
    for n in nomes:
        h_, o_ = km(n, hoje), km(n, ontem)
        dif = "" if h_ is None or o_ is None else "%+.0f" % (h_ - o_)
        trs += '<tr><td><b>%s</b></td><td>%s</td><td class="n">%s</td><td class="n">%s</td><td class="n">%s</td></tr>' % (
            esc(n), _pill_sinal(sinal.get(n)), _km(h_), _km(o_), esc(dif or "-"))
    barras_d = barras([{"nome": n, "km": km(n, hoje) or 0} for n in nomes], "km", lambda i: "%.0f km" % i["km"])
    painéis += painel("f-dia", "Hoje, %s" % hoje.strftime("%d/%m/%Y"), "Quilômetros rodados hoje (até agora) e comparação com ontem.",
                      stats(("%.0f km" % total(hoje, hoje), "Rodados hoje"), ("%.0f km" % total(ontem, ontem), "Ontem (dia todo)"), (str(len(nomes)), "Veículos rastreados"))
                      + "<h3>Km hoje por veículo</h3>" + barras_d
                      + '<h3>Detalhe</h3><div class="tw"><table><tr><th>Veículo</th><th>Último sinal</th><th class="n">Hoje</th><th class="n">Ontem</th><th class="n">Diferença</th></tr>%s</table></div>' % trs)
    # ---- Semana (últimos 7 dias)
    d7 = hoje - timedelta(days=6)
    cab = "".join('<th class="n">%s</th>' % esc("%s %02d" % (DIA_SEM[(d7 + timedelta(days=i)).weekday()], (d7 + timedelta(days=i)).day)) for i in range(7))
    trs = ""
    for n in nomes:
        cels = "".join('<td class="n">%s</td>' % _km(km(n, d7 + timedelta(days=i))) for i in range(7))
        t_, _c = soma(n, d7, hoje)
        trs += '<tr><td><b>%s</b></td><td>%s</td>%s<td class="n"><b>%s</b></td></tr>' % (esc(n), _pill_sinal(sinal.get(n)), cels, ("%.0f km" % t_) if t_ is not None else "-")
    ant = total(d7 - timedelta(days=7), d7 - timedelta(days=1))
    t7 = total(d7, hoje)
    barras_s = barras([{"nome": n, "km": soma(n, d7, hoje)[0] or 0} for n in nomes], "km", lambda i: "%.0f km" % i["km"])
    painéis += painel("f-semana", "Últimos 7 dias", "De %s até hoje." % d7.strftime("%d/%m"),
                      stats(("%.0f km" % t7, "Rodados em 7 dias"), ("%.0f km" % (t7 / 7), "Média por dia"), ("%.0f km" % ant, "7 dias anteriores"))
                      + "<h3>Km por veículo</h3>" + barras_s
                      + '<h3>Km por dia</h3><div class="tw"><table><tr><th>Veículo</th><th>Último sinal</th>%s<th class="n">Total</th></tr>%s</table></div>' % (cab, trs), True)
    # ---- Meses
    meses = []
    d = _date(INICIO_FROTA.year, INICIO_FROTA.month, 1)
    while d <= hoje:
        meses.append(d)
        d = _date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    meses = [m for m in meses if any(hist.get(n, {}).get(k) is not None for n in nomes for k in hist.get(n, {}) if k.startswith(m.strftime("%Y-%m")))] or meses[-1:]
    pills_mes = '<div class="subtabs mpills">%s</div>' % "".join('<a href="#f-m-%s">%s</a>' % (m.strftime("%Y-%m"), MESES_FROTA[m.month - 1][:3]) for m in meses)
    for m in meses:
        fim = min(hoje, _date(m.year + (m.month == 12), m.month % 12 + 1, 1) - timedelta(days=1))
        dias = [m + timedelta(days=i) for i in range((fim - m).days + 1)]
        cab = "".join('<th class="n">%s</th>' % esc(n) for n in nomes)
        trs = ""
        for dd in dias:
            vals = [km(n, dd) for n in nomes]
            ks = [x for x in vals if x is not None]
            trs += '<tr><td>%s</td>%s<td class="n"><b>%s</b></td></tr>' % (
                esc("%s %02d/%02d" % (DIA_SEM[dd.weekday()], dd.day, dd.month)), "".join('<td class="n">%s</td>' % _km(x) for x in vals), ("%.0f" % sum(ks)) if ks else "-")
        tots = [soma(n, m, fim) for n in nomes]
        trs += '<tr class="mut"><td><b>Total</b></td>%s<td class="n"><b>%.0f</b></td></tr>' % ("".join('<td class="n"><b>%s</b></td>' % _km(t[0]) for t in tots), sum(t[0] or 0 for t in tots))
        carreg = max((t[1] for t in tots), default=0)
        aviso = '<p class="mut">Histórico ainda sendo carregado: %d de %d dias (completa sozinho nas próximas atualizações).</p>' % (carreg, len(dias)) if carreg < len(dias) else ""
        tm = total(m, fim)
        painéis += painel("f-m-" + m.strftime("%Y-%m"), "%s de %d" % (MESES_FROTA[m.month - 1], m.year), "Km por dia e por veículo.",
                          pills_mes + stats(("%.0f km" % tm, "Rodados no mês"), ("%.0f km" % (tm / max(carreg, 1)), "Média por dia"), ("%d de %d" % (carreg, len(dias)), "Dias com dados"))
                          + "<h3>Km por veículo</h3>" + barras([{"nome": n, "km": t[0] or 0} for n, t in zip(nomes, tots)], "km", lambda i: "%.0f km" % i["km"])
                          + '<h3>Dia a dia</h3><div class="tw"><table><tr><th>Dia</th>%s<th class="n">Total</th></tr>%s</table></div>' % (cab, trs) + aviso)
    # ---- Ano
    cab = "".join('<th class="n">%s</th>' % esc(n) for n in nomes)
    trs = ""
    for m in meses:
        fim = min(hoje, _date(m.year + (m.month == 12), m.month % 12 + 1, 1) - timedelta(days=1))
        tots = [soma(n, m, fim) for n in nomes]
        trs += '<tr><td>%s</td>%s<td class="n"><b>%.0f</b></td></tr>' % (esc(MESES_FROTA[m.month - 1]), "".join('<td class="n">%s</td>' % _km(t[0]) for t in tots), sum(t[0] or 0 for t in tots))
    ano0 = _date(hoje.year, 1, 1)
    tots = [soma(n, ano0, hoje) for n in nomes]
    trs += '<tr class="mut"><td><b>Total %d</b></td>%s<td class="n"><b>%.0f</b></td></tr>' % (hoje.year, "".join('<td class="n"><b>%s</b></td>' % _km(t[0]) for t in tots), sum(t[0] or 0 for t in tots))
    painéis += painel("f-ano", "Ano de %d" % hoje.year, "Km por mês e por veículo (rastreador).",
                      stats(("%.0f km" % total(ano0, hoje), "Rodados no ano"), (str(len(meses)), "Meses com dados"))
                      + "<h3>Km por veículo no ano</h3>" + barras([{"nome": n, "km": t[0] or 0} for n, t in zip(nomes, tots)], "km", lambda i: "%.0f km" % i["km"])
                      + '<h3>Mês a mês</h3><div class="tw"><table><tr><th>Mês</th>%s<th class="n">Total</th></tr>%s</table></div>' % (cab, trs)
                      + ('<p class="mut">O histórico do ano ainda está sendo carregado; os totais crescem nas próximas atualizações.</p>' if fr.get("carregando") else ""))
    atual = meses[-1].strftime("%Y-%m")
    per = ('<div class="subtabs per"><a href="#f-dia">Dia</a><a href="#f-semana" class="padrao">Semana</a>'
           '<a href="#f-m-%s" class="mesbtn">Mês</a><a href="#f-ano">Ano</a></div>' % atual)
    css = ("<style>#frota:has(#f-dia:target) .per a[href=\"#f-dia\"],#frota:has(#f-ano:target) .per a[href=\"#f-ano\"],"
           "#frota:has(.mes[id^=\"f-m-\"]:target) .per a.mesbtn,#frota:not(:has(.mes:target)) .per a.padrao,"
           + ",".join('#frota:has(#f-m-%s:target) .mpills a[href="#f-m-%s"]' % (m.strftime("%Y-%m"), m.strftime("%Y-%m")) for m in meses)
           + "{background:var(--accent);border-color:var(--accent);color:#fff}</style>")
    nota = ('<p class="mut" style="margin-top:4px">Km calculado pelo histórico de posições do rastreador (estimativa). Hilux, Astra e Gerador não aparecem '
            'porque não estão nesta conta/não têm rastreador.</p>')
    return css + per + painéis + nota


def render(d):
    ct, osd, inad, ctr, fila, cm, sd = (d.get(k) for k in ("contas", "os", "inad", "contratos", "fila", "chatmix", "saude"))
    if sd is None:
        pilula = '<span class="pill att"><i></i>Saúde dos agentes: sem dados</span>'
    elif sd["problemas"] or any(r["status"] in ("erro", "nao_rodou", "sem_log") for r in sd["relatorios"]):
        pilula = '<span class="pill bad"><i></i>Há problemas nos agentes</span>'
    else:
        pilula = '<span class="pill ok"><i></i>Tudo funcionando</span>'

    # ---------------------------------------------------------------- resumo
    aten = "".join('<a class="at at-%s" href="%s"><i></i><span>%s</span></a>' % (n, esc(l), esc(t)) for n, t, l in atencoes(d))
    kp = []

    def kpi(rot, val, dica, link, cls=""):
        kp.append('<a class="kpi %s" href="%s"><span>%s</span><b>%s</b><small>%s</small></a>' % (cls, link, esc(rot), esc(str(val)), esc(dica)))
    if ct:
        hj = ct["dias"][0]
        kpi("Contas a pagar hoje", brl(hj["total"]) if hj["qtd"] else "Nenhuma", "Próximos 7 dias: " + brl(ct["semana_total"]), "#financeiro")
        kpi("Contas atrasadas", brl(ct["atrasadas_total"]), "%d contas" % ct["atrasadas_qtd"], "#financeiro", "k-warn" if ct["atrasadas_qtd"] else "k-good")
    if inad:
        kpi("Faturas de clientes vencidas", brl(inad["total"]), "%d faturas · %d clientes" % (inad["qtd"], inad["clientes"]), "#financeiro", "k-crit")
    if osd:
        kpi("OS externas abertas", osd["total"], "%d sem técnico" % osd["sem_tecnico"], "#operacao", "k-warn" if osd["sem_tecnico"] else "")
        kpi("OS fechadas hoje", osd["fechadas_hoje"], "Agendadas para hoje: %d" % osd["agendadas_hoje"], "#operacao")
    if fila and fila.get("aguardando") is not None:
        kpi("Clientes na fila do Chatmix", fila["aguardando"], "Em andamento: %s" % fila.get("andamento", "?"), "#atendimento",
            "k-warn" if (fila["aguardando"] or 0) >= 10 else "")
    if ctr:
        ativos = next((b["qtd"] for b in ctr["base"] if b["nome"] == "Ativo"), 0)
        kpi("Contratos ativos", ativos, "Ontem: %d novos, %d cancelados" % (ctr["ontem"]["novos"], ctr["ontem"]["cancelados"]), "#operacao")

    # ---------------------------------------------------------------- financeiro
    corpo = ""
    if ct:
        corpo = ('<div class="big">%s</div><div class="mut">a pagar nos próximos 7 dias</div>' % esc(brl(ct["semana_total"]))
                 + colunas(ct["dias"], "total", lambda i: ("%.0f" % i["total"]) if i["total"] else "")
                 + "<h3>Vencem hoje</h3>" + linhas(ct["hoje"])
                 + "<h3>Atrasadas: %s em %d %s</h3>" % (esc(brl(ct["atrasadas_total"])), ct["atrasadas_qtd"], "conta" if ct["atrasadas_qtd"] == 1 else "contas")
                 + linhas(ct["atrasadas_top"]))
    c_contas = cartao("Contas a pagar", "O que a empresa precisa pagar (fornecedores e despesas).", corpo, ct)
    corpo = ""
    if inad:
        corpo = ('<div class="big">%s</div><div class="mut">vencido em %d faturas de %d clientes</div><h3>Por tempo de atraso</h3>%s'
                 '<h3>Por ciclo de vencimento</h3>%s<h3>Vencem em breve</h3>'
                 '<div class="row"><span>Hoje</span><span>%s (%d)</span></div><div class="row"><span>Amanhã</span><span>%s (%d)</span></div>'
                 % (esc(brl(inad["total"])), inad["qtd"], inad["clientes"],
                    barras(inad["faixas"], "total", lambda i: "%s (%d)" % (brl(i["total"]), i["qtd"])),
                    barras(inad["ciclos"], "total", lambda i: "%s (%d)" % (brl(i["total"]), i["qtd"])),
                    esc(brl(inad["vencem"]["hoje"]["total"])), inad["vencem"]["hoje"]["qtd"],
                    esc(brl(inad["vencem"]["amanha"]["total"])), inad["vencem"]["amanha"]["qtd"]))
    c_inad = cartao("Inadimplência", "Faturas de clientes que passaram do vencimento e seguem em aberto.", corpo, inad)

    # ---------------------------------------------------------------- operação
    corpo = ""
    if osd:
        status = " · ".join("%s %d" % (k2, v) for k2, v in sorted(osd["por_status"].items()))
        trs = "".join('<tr><td>%s</td><td class="n">%d</td><td class="n">%d</td><td class="n">%d</td><td class="n">%d</td></tr>'
                      % (esc(t["nome"]), t["agendadas"], t["execucao"], t["fechadas_hoje"], t["fechadas_7d"]) for t in osd["tecnicos"])
        ant = "".join('<tr><td>%s</td><td><b>%s</b><br><span class="mut">Contrato %s</span></td><td>%s</td><td>%s</td><td class="n">%d d</td></tr>'
                      % (esc(str(o["id"])), esc(o.get("cliente", "")), esc(str(o.get("contrato") or "-")), esc(o["motivo"]), esc(o["tecnico"]), o["idade"])
                      for o in osd["antigas"])
        esq = ('<div class="stats"><div><b>%d</b><span>Abertas</span></div><div><b>%d</b><span>Sem técnico</span></div>'
               '<div><b>%d</b><span>Agendadas hoje</span></div><div><b>%d</b><span>Fechadas hoje</span></div></div>'
               '<div class="mut">Situação: %s. Internas abertas (escritório): %d.</div>'
               % (osd["total"], osd["sem_tecnico"], osd["agendadas_hoje"], osd["fechadas_hoje"], esc(status or "nenhuma"), osd["internas"])
               + "<h3>Há quanto tempo estão abertas</h3>" + barras(osd["faixas"])
               + "<h3>Fechadas por dia (externas)</h3>" + colunas(osd["serie"], "qtd", lambda i: str(i["qtd"]) if i["qtd"] else ""))
        dir_ = ('<h3>Técnicos</h3><div class="tw"><table><tr><th>Técnico</th><th class="n">Agendadas hoje</th><th class="n">Em execução</th>'
                '<th class="n">Fechou hoje</th><th class="n">Fechou em 7 dias</th></tr>%s</table></div>'
                '<h3>As OS mais antigas em aberto</h3><div class="tw"><table><tr><th>OS</th><th>Cliente / contrato</th><th>Motivo</th><th>Técnico</th><th class="n">Aberta há</th></tr>%s</table></div>'
                % (trs or '<tr><td colspan="5">Sem dados.</td></tr>', ant or '<tr><td colspan="5">Nenhuma.</td></tr>'))
        corpo = '<div class="duas"><div>%s</div><div>%s</div></div>' % (esq, dir_)
    c_os = cartao("Ordens de serviço e técnicos", "Serviços de campo (OS externas) em aberto e o trabalho de cada técnico.", corpo, osd, True)
    corpo = ""
    if ctr:
        def ev(titulo, e):
            return ('<div class="row"><span><b>%s:</b> novos %d · ativados %d · suspensos %d · cancelados %d</span></div>'
                    % (esc(titulo), e["novos"], e["ativados"], e["suspensos"], e["cancelados"]))
        corpo = ('<div class="duas"><div><div class="big">%d</div><div class="mut">contratos no total</div><h3>Base por situação</h3>%s</div>'
                 '<div><h3>Movimento da base</h3>%s%s</div></div>'
                 % (ctr["total"], barras(ctr["base"]), ev("Ontem", ctr["ontem"]), ev("Últimos 7 dias", ctr["sete_dias"])))
    c_ctr = cartao("Contratos", "Quantos clientes ativos e como a base se movimentou.", corpo, ctr, True)

    # ---------------------------------------------------------------- atendimento
    corpo, dado = "", (fila or cm)
    if fila:
        corpo += ('<div class="stats"><div><b>%s</b><span>Aguardando atendente</span></div><div><b>%s</b><span>Em andamento</span></div>'
                  '<div><b>%s</b><span>Em automação</span></div>%s</div>'
                  % (esc(str(fila.get("aguardando", "?"))), esc(str(fila.get("andamento", "?"))), esc(str(fila.get("automacao", "?"))),
                     ('<div><b>%d</b><span>Encerrados hoje (às %s)</span></div>' % (cm["hoje_total"], esc(cm["hoje_em"]))) if cm and cm["hoje_total"] is not None else ""))
    if cm:
        trs = "".join('<tr class="%s"><td>%s</td><td class="n">%d</td><td class="n">%d</td><td class="n">%s</td><td class="n">%s</td></tr>'
                      % ("mut" if a["nome"].startswith("Sem atendente") else "", esc(a["nome"]), a["hoje"], a["qtd7"], minutos_txt(a["media"]),
                         ("%.1f (%d)" % (a["nota"], a["n_notas"])) if a["nota"] is not None else "-") for a in cm["atendentes"])
        esq = ('<h3>Atendimentos encerrados por atendente</h3><div class="tw"><table><tr><th>Atendente</th><th class="n">Hoje</th><th class="n">7 dias</th>'
               '<th class="n">Tempo médio</th><th class="n">Nota (respostas)</th></tr>%s</table></div>' % trs)
        dir_ = "<h3>Encerrados por dia</h3>" + colunas(cm["serie"], "qtd", lambda i: str(i["qtd"]) if i["tem"] else "")
        if cm["assuntos"]:
            dir_ += "<h3>Assuntos mais comuns (7 dias)</h3>" + barras([{"nome": n, "qtd": q} for n, q in cm["assuntos"]])
        corpo += '<div class="duas"><div>%s</div><div>%s</div></div>' % (esq, dir_)
        if cm["dias_com_dados"] < 7:
            corpo += '<p class="mut">Histórico em formação: %d de 7 dias carregados (1 dia novo por atualização, por causa do limite do Chatmix).</p>' % cm["dias_com_dados"]
    elif fila:
        corpo += '<p class="mut">Os atendimentos por atendente aparecem aqui assim que o primeiro dia for carregado (a partir das 8h).</p>'
    c_at = cartao("Atendimento (Chatmix)", "Fila agora e o que cada atendente encerrou.", corpo, dado, True) if (fila or cm) else ""

    # ---------------------------------------------------------------- frota
    fr = d.get("frota")
    tem_frota = "frota" in d
    if fr:
        aba_frota = '<div class="aba" id="frota">%s</div>' % frota_html(fr)
    elif tem_frota:
        aba_frota = '<div class="aba" id="frota"><div class="grid">%s</div></div>' % cartao("Frota (rastreadores)", "", "", None, True)
    else:
        aba_frota = ""

    # ---------------------------------------------------------------- sistema
    corpo = ""
    if sd:
        rot = {"ok": ("ok", "Rodou"), "erro": ("bad", "Erro no log"), "nao_rodou": ("bad", "Não rodou hoje"), "sem_log": ("att", "Sem log")}
        trs = "".join('<tr><td>%s</td><td>%s</td><td>%s</td><td><span class="pill %s">%s</span></td></tr>'
                      % (esc(r["nome"]), r["hora"], esc(r["ultimo"] or "-"), rot[r["status"]][0], rot[r["status"]][1]) for r in sd["relatorios"])
        corpo = '<div class="tw"><table><tr><th>Relatório</th><th>Horário</th><th>Último registro</th><th>Situação</th></tr>%s</table></div>' % trs
        corpo += ('<h3>Servidor</h3><div class="row"><span>Memória em uso</span><span>%s</span></div><div class="row"><span>Disco em uso</span><span>%s</span></div>'
                  % (("%d%%" % sd["memoria_pct"]) if sd["memoria_pct"] is not None else "-", ("%d%%" % sd["disco_pct"]) if sd["disco_pct"] is not None else "-"))
        corpo += ("<h3>Alertas</h3>" + "".join('<p class="err">%s</p>' % esc(p) for p in sd["problemas"])) if sd["problemas"] \
            else '<p class="mut">Bot do Telegram ativo e SGP respondendo.</p>'
    c_saude = cartao("Saúde dos agentes", "Se os relatórios das 7h rodaram e se o servidor está bem.", corpo, sd)

    erros = d["secoes_com_erro"]
    aviso = ('<p class="err">Algumas partes não carregaram na última atualização: %s.</p>' % esc(", ".join(erros))) if erros else ""
    data_br = "%s/%s/%s" % (d["hoje"][8:10], d["hoje"][5:7], d["hoje"][:4])
    return ('<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<noscript><meta http-equiv="refresh" content="300"></noscript><meta name="robots" content="noindex,nofollow"><title>Painel Ferreira Telecom</title>'
            '<style>%s</style></head><body data-min="__MIN__"><div class="wrap">'
            '<header class="top"><div class="brand">%s<div><h1>Painel de operação</h1><div class="sub">%s, %s · atualizado às %s</div></div></div><div class="dir">%s<div class="ctl"><label>Atualizar a cada <select id="intv"><option value="1">1 minuto</option><option value="5">5 minutos</option><option value="10">10 minutos</option><option value="30">30 minutos</option><option value="60">1 hora</option></select></label><button type="button" id="agora">Atualizar agora</button><a class="sair" href="/sair">Sair</a><span id="msgctl"></span></div></div></header>'
            '<nav><a href="#resumo">Resumo</a><a href="#financeiro">Financeiro</a><a href="#operacao">Operação</a><a href="#atendimento">Atendimento</a>%s<a href="#abastecimento">Abastecimento</a><a href="#sistema">Sistema</a></nav>'
            '<div class="aba" id="resumo">%s<div class="atencao"><h2>O que precisa de atenção</h2>%s</div><div class="kpis">%s</div></div>'
            '<div class="aba" id="financeiro"><div class="grid">%s%s</div></div>'
            '<div class="aba" id="operacao"><div class="grid">%s%s</div></div>'
            '<div class="aba" id="atendimento"><div class="grid">%s</div></div>'
            '%s<div class="aba" id="abastecimento">%s</div>'
            '<div class="aba" id="sistema"><div class="grid">%s</div></div>'
            '<footer>Só números e totais. Única exceção: nome e contrato do cliente nas OS mais antigas em aberto (autorizado pelo dono). Nunca CPF, telefone ou endereço.</footer></div><script>%s</script></body></html>'
            % (CSS, LOGO, esc(d["dia_semana"].capitalize()), esc(data_br), esc(d["gerado_em"][-5:]), pilula,
               '<a href="#frota">Frota</a>' if tem_frota else "", aviso, aten, "".join(kp), c_contas, c_inad, c_os, c_ctr, c_at, aba_frota, aba_abastecimento((d.get("frota") or {}).get("meses")), c_saude, JS))


def gerar(saida=None):
    import fcntl
    os.makedirs(PASTA, exist_ok=True)
    trava = open(os.path.join(PASTA, "gerar.lock"), "w")
    try:
        fcntl.flock(trava, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Outra atualização do painel ainda está rodando; esta foi pulada.")
        return
    d = coletar_tudo()
    pagina = render(d)
    if saida is None:
        os.makedirs(PASTA, exist_ok=True)
        saida = os.path.join(PASTA, ARQ_PAGINA)
    tmp = saida + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(pagina)
    os.replace(tmp, saida)
    print(f"Painel atualizado ({len(pagina) // 1024} KB, {len(d['secoes_com_erro'])} parte(s) com erro).")


# ============================================================================ servidor
LOGIN_CSS = """
:root{--bg:#eef2f6;--card:#fff;--fg:#14212b;--muted:#5a6b79;--line:#dde4ea;--accent:#2e5f9e;--crit:#b3261e;--critbg:#fbe3e0;--inp:#f6f8fb}
@media (prefers-color-scheme: dark){:root{--bg:#0d1319;--card:#151f28;--fg:#e5edf2;--muted:#8fa2b0;--line:#243442;--accent:#6aa3e6;--crit:#ff8a80;--critbg:#3d1714;--inp:#0f1820;color-scheme:dark}}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px 16px;color:var(--fg);
font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
background:radial-gradient(900px 500px at 15% -10%,rgba(46,95,158,.22),transparent 60%),radial-gradient(800px 500px at 100% 110%,rgba(46,95,158,.18),transparent 60%),var(--bg)}
.box{width:100%;max-width:400px;background:var(--card);border:1px solid var(--line);border-radius:18px;padding:34px 30px 26px;box-shadow:0 12px 40px rgba(20,33,43,.12)}
.lg{display:flex;justify-content:center;margin-bottom:18px}
.lg span{background:#fff;border-radius:14px;padding:10px 18px;border:1px solid var(--line);display:flex}
.lg img{height:64px;width:auto;display:block}
h1{font-size:22px;margin:0;text-align:center;letter-spacing:-.01em}
.sub{text-align:center;color:var(--muted);font-size:14px;margin:4px 0 22px}
label{display:block;font-size:13px;font-weight:600;margin:14px 0 6px}
.campo{position:relative}
input[type=text],input[type=password]{width:100%;font:inherit;font-size:16px;color:var(--fg);background:var(--inp);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
input[type=text]:focus,input[type=password]:focus{outline:2px solid var(--accent);outline-offset:1px;border-color:var(--accent)}
.ver{position:absolute;right:6px;top:50%;transform:translateY(-50%);background:none;border:0;color:var(--accent);font:inherit;font-size:13px;font-weight:600;padding:8px 10px;cursor:pointer;display:none}
.js .ver{display:block}.js #senha{padding-right:70px}
.lem{display:flex;align-items:center;gap:8px;margin:16px 0 4px;font-size:14px;color:var(--muted);font-weight:400}
.lem input{width:18px;height:18px;accent-color:var(--accent)}
button.ent{width:100%;margin-top:18px;font:inherit;font-size:16px;font-weight:700;color:#fff;background:var(--accent);border:0;border-radius:10px;padding:13px;cursor:pointer}
button.ent:hover,button.ent:focus-visible{filter:brightness(1.08);outline:none}
.erro{background:var(--critbg);color:var(--crit);border-radius:10px;padding:10px 14px;font-size:14px;font-weight:600;margin-bottom:6px}
.rod{margin-top:22px;text-align:center;color:var(--muted);font-size:12px}
"""

LOGIN_JS = """
(function(){document.documentElement.className+=' js';var b=document.getElementById('ver'),i=document.getElementById('senha');
if(b&&i)b.addEventListener('click',function(){var m=i.type==='password';i.type=m?'text':'password';b.textContent=m?'Ocultar':'Mostrar'});})();
"""
HASH_LOGIN_JS = _b64.b64encode(_hl.sha256(LOGIN_JS.encode("utf-8")).digest()).decode()


def pagina_login(erro=""):
    aviso = '<div class="erro" role="alert">%s</div>' % esc(erro) if erro else ""
    return ('<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta name="robots" content="noindex,nofollow"><title>Entrar · Painel Ferreira Telecom</title><style>%s</style></head><body>'
            '<main class="box"><div class="lg">%s</div><h1>Painel de operação</h1><p class="sub">Entre para acompanhar a empresa</p>%s'
            '<form method="post" action="/entrar" autocomplete="on">'
            '<label for="usuario">Usuário</label><input type="text" id="usuario" name="usuario" autocomplete="username" autocapitalize="none" autocorrect="off" spellcheck="false" required autofocus>'
            '<label for="senha">Senha</label><div class="campo"><input type="password" id="senha" name="senha" autocomplete="current-password" required>'
            '<button type="button" class="ver" id="ver">Mostrar</button></div>'
            '<label class="lem"><input type="checkbox" name="lembrar" value="1" checked> Manter conectado neste aparelho por 30 dias</label>'
            '<button class="ent" type="submit">Entrar</button></form>'
            '<div class="rod">Acesso restrito · Ferreira Telecom</div></main><script>%s</script></body></html>'
            % (LOGIN_CSS, LOGO, aviso, LOGIN_JS))


INTERVALOS = (1, 5, 10, 30, 60)
ULTIMA_GERACAO = [0.0]


def ler_intervalo():
    try:
        with open(os.path.join(PASTA, "intervalo.json"), encoding="utf-8") as f:
            m = int(json.load(f).get("min", 10))
        return m if m in INTERVALOS else 10
    except (OSError, ValueError, AttributeError):
        return 10


def salvar_intervalo(m):
    os.makedirs(PASTA, exist_ok=True)
    tmp = os.path.join(PASTA, "intervalo.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"min": m}, f)
    os.replace(tmp, os.path.join(PASTA, "intervalo.json"))


def gerar_agora():
    ULTIMA_GERACAO[0] = time.time()
    gerar()


def atualizador_em_segundo_plano():
    """O próprio serviço refaz a página no intervalo escolhido na tela (o cron de 10 min continua como reserva)."""
    while True:
        time.sleep(15)
        try:
            ult = os.path.getmtime(os.path.join(PASTA, ARQ_PAGINA))
        except OSError:
            ult = 0
        if time.time() - max(ult, ULTIMA_GERACAO[0]) >= ler_intervalo() * 60 - 5:
            try:
                gerar_agora()
            except Exception as e:
                print(f"Atualização automática falhou: {type(e).__name__}", file=sys.stderr)


FALHAS, TRAVA = {}, threading.Lock()
MAX_FALHAS, BLOQUEIO_SEG = 5, 15 * 60


def servir():
    senha, usuario = os.environ.get("PAINEL_SENHA", ""), os.environ.get("PAINEL_USUARIO", "dono")
    if len(senha) < 10:
        sys.exit("Defina PAINEL_SENHA (mínimo 10 caracteres) em /etc/relatorio-sgp.env antes de iniciar o painel.")
    cert, chave = os.environ.get("PAINEL_CERT"), os.environ.get("PAINEL_KEY")
    https = bool(cert and chave)
    porta = int(os.environ.get("PAINEL_PORTA", "8443" if https else "8080"))
    esperado = (usuario + ":" + senha).encode("utf-8")
    segredo = hashlib.sha256(b"painel-sessao:" + esperado).digest()

    def novo_token(dias):
        exp = int(time.time()) + dias * 86400
        return "%d.%s" % (exp, hmac.new(segredo, str(exp).encode(), hashlib.sha256).hexdigest())

    def token_ok(tok):
        try:
            exp, _, sig = tok.partition(".")
            return int(exp) > time.time() and hmac.compare_digest(sig, hmac.new(segredo, exp.encode(), hashlib.sha256).hexdigest())
        except (ValueError, TypeError):
            return False

    class H(BaseHTTPRequestHandler):
        server_version = "painel"
        sys_version = ""
        timeout = 20  # conexão parada/lenta é derrubada em 20s (não trava o painel)

        def log_message(self, fmt, *args):  # nunca registra cabeçalhos nem senha
            print(self.client_address[0], str(args[0]) if args else "", file=sys.stderr)

        def _resp(self, codigo, corpo=b"", tipo="text/plain; charset=utf-8", extra=()):
            self.send_response(codigo)
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(len(corpo)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-%s' 'sha256-%s'; connect-src 'self'; img-src data:; base-uri 'none'; form-action 'self'" % (HASH_JS, HASH_LOGIN_JS))
            if https:
                self.send_header("Strict-Transport-Security", "max-age=31536000")
            for k2, v in extra:
                self.send_header(k2, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(corpo)

        def _cookie(self, valor, seg):
            seguro = https or self.headers.get("X-Forwarded-Proto", "") == "https"
            return "painel_sessao=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d%s" % (valor, seg, "; Secure" if seguro else "")

        def _entrar(self):
            ip, agora = self.client_address[0], time.time()
            with TRAVA:
                if FALHAS.get(ip, (0, 0))[1] > agora:
                    return self._resp(429, pagina_login("Muitas tentativas. Tente de novo em alguns minutos.").encode("utf-8"), "text/html; charset=utf-8")
            try:
                n = min(int(self.headers.get("Content-Length", "0")), 2048)
                dados = urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace"))
            except (ValueError, OSError):
                dados = {}
            u, sn = (dados.get("usuario", [""])[0]).strip(), dados.get("senha", [""])[0]
            if hmac.compare_digest((u + ":" + sn).encode("utf-8"), esperado):
                with TRAVA:
                    FALHAS.pop(ip, None)
                lembrar = dados.get("lembrar", [""])[0] == "1"
                dias = 30 if lembrar else 1
                return self._resp(303, b"", extra=[("Location", "/"), ("Set-Cookie", self._cookie(novo_token(dias), dias * 86400))])
            with TRAVA:
                n_f = FALHAS.get(ip, (0, 0))[0] + 1
                FALHAS[ip] = (0, agora + BLOQUEIO_SEG) if n_f >= MAX_FALHAS else (n_f, 0)
            time.sleep(0.8)  # atrasa quem tenta adivinhar
            return self._resp(401, pagina_login("Usuário ou senha incorretos.").encode("utf-8"), "text/html; charset=utf-8")

        def _autorizado(self):
            ip, agora = self.client_address[0], time.time()
            with TRAVA:
                n, ate = FALHAS.get(ip, (0, 0))
                if ate > agora:
                    return None  # bloqueado
            for parte in self.headers.get("Cookie", "").split(";"):
                k_, _, v_ = parte.strip().partition("=")
                if k_ == "painel_sessao" and token_ok(v_):
                    return True
            cab = self.headers.get("Authorization", "")
            ok = False
            if cab.startswith("Basic "):
                try:
                    ok = hmac.compare_digest(base64.b64decode(cab[6:], validate=True), esperado)
                except (ValueError, TypeError):
                    ok = False
            with TRAVA:
                if ok:
                    FALHAS.pop(ip, None)
                elif cab:  # só conta quando tentou uma senha
                    n = n + 1
                    FALHAS[ip] = (0, agora + BLOQUEIO_SEG) if n >= MAX_FALHAS else (n, 0)
            return ok

        def do_GET(self):
            r = self._autorizado()
            if r is None:
                return self._resp(429, "Muitas tentativas. Tente mais tarde.".encode())
            rota_ = self.path.split("?")[0]
            if rota_ == "/sair":
                return self._resp(303, b"", extra=[("Location", "/"), ("Set-Cookie", self._cookie("", 0))])
            if not r:
                return self._resp(200, pagina_login().encode("utf-8"), "text/html; charset=utf-8")
            if self.path.split("?")[0] not in ("/", "/index.html"):
                return self._resp(404, b"Nao encontrado.")
            try:
                with open(os.path.join(PASTA, ARQ_PAGINA), "rb") as f:
                    corpo = f.read()
            except OSError:
                return self._resp(503, "O painel ainda não foi gerado. Aguarde alguns minutos.".encode())
            corpo = corpo.replace(b"__MIN__", str(ler_intervalo()).encode())
            self._resp(200, corpo, "text/html; charset=utf-8")

        do_HEAD = do_GET

        def do_POST(self):
            if self.path.split("?")[0] == "/entrar":
                return self._entrar()
            r = self._autorizado()
            if r is None:
                return self._resp(429, "Muitas tentativas. Tente mais tarde.".encode())
            if not r:
                return self._resp(401, "Acesso restrito.".encode())
            if self.headers.get("X-Painel") != "1":  # barra formulários de outros sites
                return self._resp(403, b"Pedido nao aceito.")
            rota, _, qs = self.path.partition("?")
            if rota == "/intervalo":
                try:
                    m = int(urllib.parse.parse_qs(qs).get("min", [""])[0])
                except ValueError:
                    m = 0
                if m not in INTERVALOS:
                    return self._resp(400, b"Intervalo invalido.")
                try:
                    salvar_intervalo(m)
                except OSError:
                    return self._resp(500, b"Nao consegui salvar.")
                return self._resp(200, b"ok")
            if rota == "/atualizar":
                if time.time() - ULTIMA_GERACAO[0] > 20:  # evita apertar em sequência
                    try:
                        gerar_agora()
                    except Exception as e:
                        print(f"Atualizar agora falhou: {type(e).__name__}", file=sys.stderr)
                        return self._resp(500, b"Falhou.")
                return self._resp(200, b"ok")
            return self._resp(404, b"Nao encontrado.")

    class Servidor(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, request, client_address):  # varreduras/handshake falho: sem traceback no log
            pass

    srv = Servidor((os.environ.get("PAINEL_BIND", "0.0.0.0"), porta), H)
    if https:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert, chave)
        # handshake na thread da conexão (não no accept): um cliente parado não trava o servidor
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
    print(f"Painel no ar na porta {porta} ({'HTTPS' if https else 'HTTP, sem cadeado'}).", file=sys.stderr)
    threading.Thread(target=atualizador_em_segundo_plano, daemon=True).start()
    srv.serve_forever()


if __name__ == "__main__":
    if "--servir" in sys.argv:
        servir()
    elif "--gerar" in sys.argv:
        saida = sys.argv[sys.argv.index("--saida") + 1] if "--saida" in sys.argv else None
        gerar(saida)
    else:
        sys.exit("Use --gerar (atualiza a página) ou --servir (coloca no ar).")
