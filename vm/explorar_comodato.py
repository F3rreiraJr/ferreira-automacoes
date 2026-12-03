#!/usr/bin/env python3
"""Explora (SÓ LEITURA) se o SGP informa equipamento/comodato por contrato (ex.: ONT Tenda).
Imprime apenas NOMES de campos, tipos e contagens. Nunca valores de cliente (nome, CPF, telefone, endereço).
Uso: python3 explorar_comodato.py --sem-envio"""
import re
import sys
from collections import Counter

import comum

PISTA = re.compile(r"comodato|equip|ont\b|onu|modelo|serial|mac|marca|tenda|roteador|aparelho|patrimonio|patrimônio", re.I)


def caminhos(o, pref=""):
    if isinstance(o, dict):
        for k, v in o.items():
            yield from caminhos(v, f"{pref}.{k}" if pref else k)
    elif isinstance(o, list):
        yield pref + "[]", o
        for v in o[:3]:
            yield from caminhos(v, pref + "[]")
    else:
        yield pref, o


def main():
    r = comum.sgp("/api/ura/listacontrato/", offset=0, limit=50)
    chaves = [k for k, v in (r.items() if isinstance(r, dict) else []) if isinstance(v, list)]
    print("Chaves da resposta:", ", ".join(r.keys()) if isinstance(r, dict) else type(r).__name__)
    lista = r.get(chaves[0], []) if chaves else []
    print(f"Contratos lidos: {len(lista)}")
    achados = Counter()
    for c in lista:
        for caminho, v in caminhos(c):
            if PISTA.search(caminho):
                preenchido = v not in (None, "", [], {}, 0, "0")
                achados[(caminho, type(v).__name__, preenchido)] += 1
    print("\nCampos que parecem equipamento/comodato (caminho | tipo | preenchido? | vezes):")
    for (cam, tipo, pre), n in sorted(achados.items()):
        print(f"- {cam} | {tipo} | {'sim' if pre else 'vazio'} | {n}")
    if not achados:
        print("- nenhum: a lista de contratos não traz equipamento. Será preciso outro endpoint ou a exportação do SGP.")


if __name__ == "__main__":
    main()
