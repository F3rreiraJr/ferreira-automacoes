#!/usr/bin/env python3
"""Mobiltracker (rastreamento dos veículos): só LEITURA. Chave em MOBILTRACKER_KEY (/etc/relatorio-sgp.env); nunca é impressa.
Uso:  python3 mobiltracker.py --testar     (mostra veículos, km dos últimos 7 dias e status; sem coordenadas)"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta

import comum as c

BASE = os.environ.get("MOBILTRACKER_URL", "https://api.mobiltracker.com.br").rstrip("/")


def _chave():
    """MOBILTRACKER_KEY do ambiente; se o serviço começou antes da chave existir, lê direto do arquivo de configuração."""
    v = os.environ.get("MOBILTRACKER_KEY", "").strip()
    if v:
        return v
    try:
        with open("/etc/relatorio-sgp.env", encoding="utf-8") as f:
            for linha in f:
                if linha.startswith("MOBILTRACKER_KEY="):
                    return linha.split("=", 1)[1].strip().strip("\"'")
    except OSError:
        pass
    return ""


def api(caminho, **params):
    chave = _chave()
    if not chave:
        raise RuntimeError("MOBILTRACKER_KEY não está definida em /etc/relatorio-sgp.env")
    url = BASE + caminho + (("?" + urllib.parse.urlencode(params)) if params else "")
    req = urllib.request.Request(url, headers={"Authorization": "AuthDevice " + chave, "Accept": "application/json",
                                               "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) FerreiraTelecom"})
    return json.loads(c.abrir(req, timeout=60))


def km_por_dia(dias=7):
    """{nome_do_veiculo: {'AAAA-MM-DD': km}} dos últimos N dias (distância em metros na API -> km)."""
    fim = c.hoje()
    ini = fim - timedelta(days=dias - 1)
    r = api("/tracker-day-summary", start=ini.isoformat(), end=fim.isoformat())
    out = {}
    for s in r.get("summaries", []):
        nome = s.get("trackerName") or str(s.get("trackerId"))
        out[nome] = {(d.get("reportDate") or "")[:10]: (d.get("distance") or 0) / 1000.0 for d in s.get("trackerDaySummaries", [])}
    return out, r.get("lastUpdate")


def status_rastreadores():
    return api("/trackers/status")


def testar():
    try:
        km, atual = km_por_dia(7)
    except urllib.error.HTTPError as e:
        sys.exit(f"A API respondeu erro {e.code} (401/403 = chave inválida ou sem permissão).")
    except (urllib.error.URLError, RuntimeError, ValueError) as e:
        sys.exit(f"Falhou: {type(e).__name__}: {e}")
    print(f"{len(km)} rastreador(es). Relatório atualizado em: {atual}")
    for nome, dias in sorted(km.items()):
        print(f"- {nome}: {sum(dias.values()):.0f} km em 7 dias ({len(dias)} dia(s) com dados)")
    try:
        st = status_rastreadores()
        print(f"Status recebido de {len(st)} rastreador(es).")
        cont = {}
        for t in st:
            for k, v in (t.get("status") or {}).items():
                cont[f"{k}={v}"] = cont.get(f"{k}={v}", 0) + 1
        for k, n in sorted(cont.items()):
            print(f"  {k}: {n}")
    except (urllib.error.URLError, ValueError) as e:
        print(f"Status indisponível: {type(e).__name__}")


if __name__ == "__main__":
    if "--testar" in sys.argv:
        testar()
    else:
        print(__doc__)
