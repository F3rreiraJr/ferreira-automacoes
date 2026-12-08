#!/usr/bin/env python3
"""Relatório de ATIVAÇÕES (contratos novos) e CANCELAMENTOS do ano, mês a mês. SÓ LEITURA no SGP.
Só contagens: nunca nome, CPF, telefone, e-mail ou endereço. Usa /api/ura/listacontrato/ (data_cadastro, data_status, status, motivo_status, pop_id).
Uso: python3 relatorio_ativacoes.py --sem-envio [--ano 2026]"""
import argparse
import re
from collections import Counter
from datetime import datetime

import comum

MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


def data(v):
    """Aceita 2026-03-05, 2026-03-05 10:00:00, 05/03/2026 e variações. None se não entender."""
    s = str(v or "").strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s) or None
    if m:
        return int(m[1]), int(m[2])
    m = re.match(r"(\d{2})/(\d{2})/(\d{4})", s)
    if m:
        return int(m[3]), int(m[2])
    return None


def carregar():
    r = comum.sgp("/api/ura/listacontrato/")
    if isinstance(r, dict):
        r = r.get("contratos") or next((v for v in r.values() if isinstance(v, list)), [])
    return [c for c in r if isinstance(c, dict)]


def eh_cancelado(c):
    return "cancel" in str(c.get("status", "")).lower()


def montar(contratos, ano):
    cad, canc = Counter(), Counter()
    motivos, status = Counter(), Counter(str(c.get("status", "?")) for c in contratos)
    novos_ja_cancelados = sem_data = 0
    for c in contratos:
        d = data(c.get("data_cadastro"))
        if d and d[0] == ano:
            cad[d[1]] += 1
            if eh_cancelado(c):
                novos_ja_cancelados += 1
        if eh_cancelado(c):
            ds = data(c.get("data_status"))
            if not ds:
                sem_data += 1
            elif ds[0] == ano:
                canc[ds[1]] += 1
                motivos[(str(c.get("motivo_status") or "").strip() or "sem motivo informado")[:60]] += 1
    L = [f"ATIVAÇÕES E CANCELAMENTOS DE {ano}",
         f"Contratos lidos no SGP: {len(contratos)}. Situação atual: " + ", ".join(f"{k} {v}" for k, v in status.most_common()) + ".", ""]
    L.append("Mês    | Novos | Cancel. | Saldo")
    tn = tc = 0
    ate = datetime.now().month if ano == datetime.now().year else 12
    for m in range(1, ate + 1):
        n, k = cad[m], canc[m]
        tn, tc = tn + n, tc + k
        L.append(f"{MESES[m-1]:<6} | {n:>5} | {k:>7} | {n-k:+d}")
    L.append(f"Total  | {tn:>5} | {tc:>7} | {tn-tc:+d}")
    if tn:
        L.append(f"\nDos {tn} contratos novos de {ano}, {novos_ja_cancelados} já estão cancelados ({100*novos_ja_cancelados/tn:.0f}%).")
    if motivos:
        L.append("\nPrincipais motivos de cancelamento:")
        L += [f"- {m}: {n}" for m, n in motivos.most_common(8)]
    L.append("\nComo ler: 'Novos' = contratos cadastrados no mês (data de cadastro); 'Cancel.' = contratos hoje cancelados, pela data da mudança de situação. "
             "Contrato que cancelou e voltou não aparece como cancelado. Se o SGP não lista contratos já cancelados, os cancelamentos ficam menores que o real.")
    if sem_data:
        L.append(f"Atenção: {sem_data} contratos cancelados sem data de situação (não entram na tabela).")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ano", type=int, default=datetime.now().year)
    ap.add_argument("--sem-envio", action="store_true")
    a = ap.parse_args()
    print(montar(carregar(), a.ano))


if __name__ == "__main__":
    main()
