#!/usr/bin/env python3
"""Mobiltracker (rastreamento dos veículos): só LEITURA. Chave em MOBILTRACKER_KEY (/etc/relatorio-sgp.env); nunca é impressa.
Uso:  python3 mobiltracker.py --testar     (mostra veículos, km dos últimos 7 dias e status; sem coordenadas)"""
import json
import math
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import comum as c

# Nome no rastreador -> nome usado no painel/Abastecimento (confirmado pelo dono em 30/11/2026).
# Sem rastreador: Hilux (não aparece na conta), Astra e Gerador.
VEICULO = {"fan 150": "Moto", "siena": "Siena", "strada qsc-8525": "Strada", "uno mxm 7238": "Uno branco", "uno mille": "Uno prata"}


def nome_veiculo(nome_rastreador):
    return VEICULO.get((nome_rastreador or "").strip().lower(), (nome_rastreador or "").strip())


BASE = os.environ.get("MOBILTRACKER_URL", "https://api.mobiltracker.com.br").rstrip("/")


def _var(conta):
    return "MOBILTRACKER_KEY" if conta == 1 else f"MOBILTRACKER_KEY_{conta}"


def contas_com_chave():
    """Contas da Mobiltracker com chave configurada (1 = MOBILTRACKER_KEY; 2 = MOBILTRACKER_KEY_2, a da Hilux...)."""
    return [n for n in (1, 2, 3) if _chave(n)]


def _chave(conta=1):
    """Chave da conta no ambiente; se o serviço começou antes da chave existir, lê direto do arquivo de configuração."""
    v = os.environ.get(_var(conta), "").strip()
    if v:
        return v
    try:
        with open("/etc/relatorio-sgp.env", encoding="utf-8") as f:
            for linha in f:
                if linha.startswith(_var(conta) + "="):
                    return linha.split("=", 1)[1].strip().strip("\"'")
    except OSError:
        pass
    return ""


def api(caminho, conta=1, **params):
    chave = _chave(conta)
    if not chave:
        raise RuntimeError(f"{_var(conta)} não está definida em /etc/relatorio-sgp.env")
    url = BASE + caminho + (("?" + urllib.parse.urlencode(params)) if params else "")
    req = urllib.request.Request(url, headers={"Authorization": "AuthDevice " + chave, "Accept": "application/json",
                                               "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) FerreiraTelecom"})
    return json.loads(c.abrir(req, timeout=60))


def km_por_dia(dias=7, conta=1):
    """{nome_do_veiculo: {'AAAA-MM-DD': km}} dos últimos N dias (distância em metros na API -> km)."""
    fim = c.hoje()
    ini = fim - timedelta(days=dias - 1)
    r = api("/tracker-day-summary", conta, start=ini.isoformat(), end=fim.isoformat())
    out = {}
    for s in r.get("summaries", []):
        nome = s.get("trackerName") or str(s.get("trackerId"))
        out[nome] = {(d.get("reportDate") or "")[:10]: (d.get("distance") or 0) / 1000.0 for d in s.get("trackerDaySummaries", [])}
    return out, r.get("lastUpdate")


def status_rastreadores(conta=1):
    return api("/trackers/status", conta)


def rastreadores():
    """{(conta, id): nome} de todas as contas com chave. Só o relatório diário traz o nome; o id também vem do status."""
    out = {}
    fim = c.hoje()
    for conta in contas_com_chave():
        try:
            for t in api("/trackers/status", conta):
                out[(conta, t.get("trackerId"))] = str(t.get("trackerId"))
        except (urllib.error.URLError, ValueError):
            pass
        r = api("/tracker-day-summary", conta, start=(fim - timedelta(days=30)).isoformat(), end=fim.isoformat())
        for s_ in r.get("summaries", []):
            out[(conta, s_.get("trackerId"))] = (s_.get("trackerName") or str(s_.get("trackerId"))).strip()
    return out


FORMATOS_DATA = ("%Y-%m-%dT%H%M%SZ", "%Y-%m-%dT%H:%M:%SZ", "%Y%m%dT%H%M%SZ")  # o exemplo da documentação usa o 1º
_formato_ok = [0]


def _utc(dia, hora_local=0, formato=None):
    """Início do dia local (Fortaleza, UTC-3) em UTC ISO."""
    d = datetime(dia.year, dia.month, dia.day, tzinfo=timezone(timedelta(hours=-3))) + timedelta(hours=hora_local)
    return d.astimezone(timezone.utc).strftime(formato or FORMATOS_DATA[_formato_ok[0]])


def _historico(tid, dia, conta, dia_fim=None):
    """Histórico de posições de [dia, dia_fim) (dia_fim padrão: dia seguinte). Se o formato da data for recusado, tenta os outros."""
    ultimo = None
    dia_fim = dia_fim or dia + timedelta(days=1)
    for i in [_formato_ok[0]] + [k for k in range(len(FORMATOS_DATA)) if k != _formato_ok[0]]:
        f = FORMATOS_DATA[i]
        try:
            pts = api(f"/trackers/{tid}/history/{_utc(dia, formato=f)}/{_utc(dia_fim, formato=f)}", conta,
                      distance=30, accuracy="high")
            _formato_ok[0] = i
            return pts
        except urllib.error.HTTPError as e:
            ultimo = e
    raise ultimo


def _dist_km(a, b):
    r = 6371.0
    p1, p2 = math.radians(a["latitude"]), math.radians(b["latitude"])
    dp, dl = p2 - p1, math.radians(b["longitude"] - a["longitude"])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def _soma_km(pts, por_dia=None):
    """Soma km entre pontos; ignora saltos de GPS impossíveis. Se por_dia (dict) for dado, soma por dia local (Fortaleza)."""
    pts = [p_ for p_ in pts if isinstance(p_, dict) and p_.get("latitude") is not None]
    total = 0.0
    for a_, b_ in zip(pts, pts[1:]):
        d = _dist_km(a_, b_)
        try:
            t1 = datetime.fromisoformat((a_.get("endTimestamp") or a_["timestamp"]).replace("Z", "+00:00"))
            t2 = datetime.fromisoformat(b_["timestamp"].replace("Z", "+00:00"))
            h = max((t2 - t1).total_seconds() / 3600, 1e-6)
        except (KeyError, ValueError):
            h, t2 = 1, None
        if d / h <= 180:
            total += d
            if por_dia is not None and t2 is not None:
                k = t2.astimezone(timezone(timedelta(hours=-3))).date().isoformat()
                por_dia[k] = por_dia.get(k, 0.0) + d
    return total, len(pts)


def km_por_dias(tid, d0, d1, conta=1):
    """{'AAAA-MM-DD': km} de d0 a d1 (inclusive) com UMA consulta (dias sem movimento = 0)."""
    pts = _historico(tid, d0, conta, d1 + timedelta(days=1))
    por = {}
    _soma_km(pts, por)
    out, d = {}, d0
    while d <= d1:
        out[d.isoformat()] = round(por.get(d.isoformat(), 0.0), 1)
        d += timedelta(days=1)
    return out


def km_do_dia(tid, dia, conta=1):
    """Km rodados no dia (Fortaleza) somando as distâncias entre os pontos do histórico. Ignora saltos de GPS impossíveis."""
    return _soma_km(_historico(tid, dia, conta))


def ultima_posicao_em(tid, conta=1):
    r = api(f"/trackers/{tid}/last-location", conta)
    return r.get("time")


def testar():
    try:
        nomes = rastreadores()
    except urllib.error.HTTPError as e:
        sys.exit(f"A API respondeu erro {e.code} (401/403 = chave inválida ou sem permissão).")
    except (urllib.error.URLError, RuntimeError, ValueError) as e:
        sys.exit(f"Falhou: {type(e).__name__}: {e}")
    print(f"{len(nomes)} rastreador(es).")
    hoje = c.hoje()
    agora = datetime.now(timezone.utc)
    for (conta, tid), nome in sorted(nomes.items(), key=lambda x: x[1]):
        linha = [f"- {nome_veiculo(nome)} (rastreador \"{nome}\", conta {conta}, id {tid}):"]
        try:
            t = ultima_posicao_em(tid, conta)
            idade = (agora - datetime.fromisoformat(t.replace("Z", "+00:00"))).total_seconds() / 3600
            linha.append(f"último sinal há {idade:.1f} h" if idade < 48 else f"último sinal há {idade / 24:.0f} dias")
        except Exception as e:
            linha.append(f"sem posição ({type(e).__name__})")
        for rot, dia in (("ontem", hoje - timedelta(days=1)), ("hoje", hoje)):
            try:
                km, n = km_do_dia(tid, dia, conta)
                linha.append(f"{rot}: {km:.0f} km ({n} pontos)")
            except urllib.error.HTTPError as e:
                linha.append(f"{rot}: erro HTTP {e.code}")
            except Exception as e:
                linha.append(f"{rot}: erro {type(e).__name__}")
        print(" ".join(linha))


def periodo(ini, fim):
    """Texto com os km por veículo e por dia entre duas datas (inclusive). Até 31 dias."""
    from datetime import date
    d0, d1 = date.fromisoformat(ini), date.fromisoformat(fim)
    if d1 < d0 or (d1 - d0).days > 30:
        return "Período inválido (use no máximo 31 dias)."
    dias = [d0 + timedelta(days=i) for i in range((d1 - d0).days + 1)]
    nomes = rastreadores()
    ab = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
    out = [f"Km rodados de {d0.strftime('%d/%m')} a {d1.strftime('%d/%m/%Y')} (rastreador, estimativa):"]
    geral = 0.0
    for (conta, tid), nome in sorted(nomes.items(), key=lambda x: nome_veiculo(x[1])):
        vals, falhou = [], False
        for d in dias:
            try:
                vals.append(km_do_dia(tid, d, conta)[0])
            except Exception:
                vals.append(None)
                falhou = True
        tot = sum(v for v in vals if v is not None)
        geral += tot
        det = " · ".join(f"{ab[d.weekday()]} {v:.0f}" for d, v in zip(dias, vals) if v is not None) if len(dias) <= 8 else ""
        out.append(f"- {nome_veiculo(nome)}: {tot:.0f} km" + (f" ({det})" if det else "") + (" — alguns dias sem dados" if falhou else ""))
    out.append(f"Total da frota rastreada: {geral:.0f} km")
    return "\n".join(out)


if __name__ == "__main__":
    if "--periodo" in sys.argv:
        i = sys.argv.index("--periodo")
        print(periodo(sys.argv[i + 1], sys.argv[i + 2]))
    elif "--testar" in sys.argv:
        testar()
    else:
        print(__doc__)
