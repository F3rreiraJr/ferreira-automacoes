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
    r = comum.sgp("/api/ura/listacontrato/")
    if isinstance(r, dict):
        print("Chaves da resposta:", ", ".join(r.keys()))
        r = r.get("contratos") or next((v for v in r.values() if isinstance(v, list)), [])
    lista = [x for x in r if isinstance(x, dict)][:300]
    print(f"Contratos lidos (amostra): {len(lista)}")
    achados = Counter()
    for c in lista:
        for caminho, v in caminhos(c):
            if PISTA.search(caminho):
                preenchido = v not in (None, "", [], {}, 0, "0")
                achados[(caminho, type(v).__name__, preenchido)] += 1
    print("\nCampos que parecem equipamento/comodato (caminho | tipo | preenchido? | vezes):")
    for (cam, tipo, pre), n in sorted(achados.items()):
        print(f"- {cam} | {tipo} | {'sim' if pre else 'vazio'} | {n}")
    detalhe_e_sondas(lista)
    if not achados:
        print("- nenhum: a lista de contratos não traz equipamento. Será preciso outro endpoint ou a exportação do SGP.")


def nomes_campos(o):
    return sorted({re.sub(r"\[\]", "[]", c) + ":" + type(v).__name__ for c, v in caminhos(o) if c})


def detalhe_e_sondas(lista):
    """Só nomes de campos. 1) todos os campos de um contrato; 2) contrato pedido individualmente; 3) endpoints candidatos."""
    if not lista:
        return
    c0 = lista[0]
    print("\nCampos de um contrato da lista (nomes):")
    print(", ".join(nomes_campos(c0))[:2500])
    idc = next((c0.get(k) for k in ("contrato", "id", "contratoId", "id_contrato") if c0.get(k)), None)
    if idc:
        try:
            d = comum.sgp("/api/ura/listacontrato/", contrato=idc)
            d = d.get("contratos", d) if isinstance(d, dict) else d
            d0 = d[0] if isinstance(d, list) and d else d
            extra = sorted(set(nomes_campos(d0)) - set(nomes_campos(c0))) if isinstance(d0, dict) else []
            print("\nCampos a mais ao pedir o contrato sozinho:", ", ".join(extra)[:1500] or "nenhum")
        except SystemExit as e:
            print("\nPedido individual falhou:", str(e)[:150])
        print("\nEndpoints candidatos (só leitura; mostra status e nomes de campos):")
        for ep in ("/api/ura/comodato/", "/api/ura/equipamentos/", "/api/ura/contratoequipamento/list/",
                   "/api/ura/contrato/equipamentos/", "/api/ura/produtos/", "/api/ura/servicos/"):
            try:
                r = comum.sgp(ep, contrato=idc)
                x = r[0] if isinstance(r, list) and r else r
                print(f"- {ep}: ok; {', '.join(nomes_campos(x))[:300] if isinstance(x, (dict, list)) else type(x).__name__}")
            except SystemExit as e:
                print(f"- {ep}: {str(e)[:70]}")


if __name__ == "__main__":
    main()
