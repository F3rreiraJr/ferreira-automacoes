#!/usr/bin/env python3
"""
Cruza os LEADS que apareceram nas conversas do Chatmix com os LEADS cadastrados no SGP,
para achar quem deixou de abrir o lead no SGP (e cobrar o atendente certo).

Só lê arquivos. Não altera nada no SGP nem no Chatmix e não manda mensagem para ninguém, exceto o resumo
(só contagens por atendente) para o dono no Telegram, se pedido com --telegram.
Privacidade: o relatório guarda só PROTOCOLO, data, canal, atendente e os 4 últimos dígitos do telefone.
Nunca nome, CPF, endereço nem telefone inteiro. (Quem precisa do telefone completo procura pelo protocolo no Chatmix.)

PASSO 1 - lista de leads do Chatmix (uma destas formas):
  a) já pronta: CSV/JSONL com colunas  protocolo, telefone, data, atendente, canal   (use --chatmix ARQUIVO)
  b) extraída das conversas: --extrair-conversas conversas.jsonl --atendimentos atendimentos.jsonl
        --telefones telefones.jsonl   (linhas {"id": 123, "telefone": "8399..."}; fica só no servidor)
     O script procura conversas em que o CLIENTE pede para contratar / colocar internet / ver planos
     (veja detectar_lead) e grava a lista em --saida-chatmix.
PASSO 2 - lista de leads do SGP: exportação do SGP em CSV ou XLSX (--sgp ARQUIVO). As colunas são reconhecidas pelo nome
  (telefone/celular/whatsapp, data de cadastro, vendedor/usuário). Se o nome for outro, use --col-telefone, --col-data, --col-vendedor.

Uso:
  python3 cruzar_leads.py --sgp leads_sgp.xlsx --chatmix leads_chatmix.csv [--janela-dias 3] [--saida DIR] [--telegram]
"""
import argparse
import csv
import io
import json
import os
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timedelta

# ----------------------------------------------------------------------------------------------- leitura de tabelas
ALIAS = {
    "telefone": ["telefone", "celular", "whatsapp", "fone", "tel", "contato", "numero", "número", "phone", "telefone1",
                 "telefone celular", "celular1"],
    "data": ["data_cadastro", "data cadastro", "datacadastro", "cadastro", "dt_cadastro", "criado_em", "criado", "data",
             "created_at", "data_criacao", "data criação", "data de cadastro"],
    "vendedor": ["vendedor", "usuario", "usuário", "atendente", "responsavel", "responsável", "cadastrado_por",
                 "cadastrado por", "operador", "usuario_cadastro"],
    "protocolo": ["protocolo", "protocol", "atendimento", "id_atendimento"],
    "canal": ["canal", "fila", "setor"],
}


def _norm_col(s):
    return re.sub(r"\s+", " ", str(s or "").strip().lower())


def ler_xlsx(caminho):
    """Leitor mínimo de .xlsx (1ª planilha) só com a biblioteca padrão."""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(caminho) as z:
        compart = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns):
                compart.append("".join(t.text or "" for t in si.iter("{%s}t" % ns["m"])))
        nome = sorted(n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml", n))[0]
        linhas = []
        for row in ET.fromstring(z.read(nome)).iter("{%s}row" % ns["m"]):
            vals = {}
            for c in row.findall("m:c", ns):
                ref = re.match(r"([A-Z]+)", c.get("r")).group(1)
                col = 0
                for ch in ref:
                    col = col * 26 + ord(ch) - 64
                v = c.find("m:v", ns)
                if c.get("t") == "s" and v is not None:
                    val = compart[int(v.text)]
                elif c.get("t") == "inlineStr":
                    val = "".join(t.text or "" for t in c.iter("{%s}t" % ns["m"]))
                else:
                    val = v.text if v is not None else ""
                vals[col] = val
            if vals:
                linhas.append([vals.get(i, "") for i in range(1, max(vals) + 1)])
    return linhas


def ler_tabela(caminho):
    """Devolve lista de dicts (chaves = nome da coluna normalizado). Aceita .xlsx, .csv (; , tab) e .jsonl."""
    low = caminho.lower()
    if low.endswith(".xlsx"):
        linhas = ler_xlsx(caminho)
    elif low.endswith((".jsonl", ".json")):
        with open(caminho, encoding="utf-8") as f:
            reg = [json.loads(l) for l in f if l.strip()]
        return [{_norm_col(k): v for k, v in r.items()} for r in reg]
    else:
        with open(caminho, "rb") as f:
            bruto = f.read()
        try:
            texto = bruto.decode("utf-8-sig")
        except UnicodeDecodeError:
            texto = bruto.decode("latin-1")
        try:
            dial = csv.Sniffer().sniff(texto[:5000], delimiters=";,\t|")
        except csv.Error:
            dial = csv.excel
        linhas = list(csv.reader(io.StringIO(texto), dial))
    if not linhas:
        return []
    cab = [_norm_col(c) for c in linhas[0]]
    return [dict(zip(cab, l)) for l in linhas[1:] if any(str(x).strip() for x in l)]


def achar_col(reg, campo, forcada=None):
    if forcada:
        return _norm_col(forcada)
    cols = list(reg[0].keys()) if reg else []
    for a in ALIAS[campo]:
        if a in cols:
            return a
    for a in ALIAS[campo]:  # parecido (ex.: "telefone celular do cliente")
        for c in cols:
            if a in c:
                return c
    return None


# ------------------------------------------------------------------------------------------------ normalizações
def chave_telefone(v):
    """Últimos 8 dígitos (ignora DDI, DDD e o 9º dígito, que muitas vezes aparece só de um lado)."""
    d = re.sub(r"\D", "", str(v or ""))
    return d[-8:] if len(d) >= 8 else ""


def mascara(v):
    d = re.sub(r"\D", "", str(v or ""))
    return "***" + d[-4:] if len(d) >= 4 else "***"


def parse_data(v):
    s = str(v or "").strip()
    if not s:
        return None
    if re.fullmatch(r"\d{5}(\.\d+)?", s):  # data serial do Excel
        return datetime(1899, 12, 30) + timedelta(days=float(s))
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y",
                "%d-%m-%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(s[:19] if "T" in s or ":" in s else s[:10], fmt)
        except ValueError:
            continue
    return None


# ------------------------------------------------------------------------------------------ detecção de lead (Chatmix)
_COMPRA = re.compile(
    r"(quero|queria|gostaria de|desejo|preciso|tenho interesse em|estou querendo|quer[oi]a)\s.{0,40}"
    r"(contrat|assin|instala[cç][aã]o nova|colocar internet|botar (a )?internet|solicitar (uma )?internet|internet (nova|na minha|no meu|pra|para))"
    r"|colocar (a )?internet|botar (a )?internet|nova instala[cç][aã]o|novo ponto|ponto adicional"
    r"|quais (s[aã]os? )?(os )?(planos|pacotes)|(valor|pre[cç]o)s? (d[oe]s? )?(planos?|pacotes?)"
    r"|quanto (custa|fica|[eé]) (o )?(plano|a internet)|tem (cobertura|sinal|viabilidade) (na|no|em|pra|para)"
    r"|(fazem|atendem) (instala[cç][aã]o|na minha)|aumentar (a )?velocidade|(mudar|trocar|migrar) (de |para o |pro )?plano",
    re.I)
_NAO_LEAD = re.compile(
    r"cancel|\bsenha\b|boleto|fatura|pagamento|pagar|paguei|atras|d[eé]bito|segunda via|2.? via|app de canais|"
    r"canais|aplicativo|deezer|sem internet|n[aã]o (est[aá] )?(funciona|conecta)|lent[ao]|caindo|mudan[cç]a de endere|"
    r"mudar (de )?endere", re.I)


def detectar_lead(textos_cliente):
    """True se alguma mensagem do CLIENTE indica interesse em contratar/ver planos/instalar internet nova."""
    for t in textos_cliente:
        if _COMPRA.search(t) and not _NAO_LEAD.search(t):
            return True
    return False


def extrair_leads(conversas, atendimentos, telefones, saida):
    atend = {}
    with open(atendimentos, encoding="utf-8") as f:
        for l in f:
            try:
                a = json.loads(l)
            except ValueError:
                continue  # linha incompleta (a coleta pode estar gravando agora)
            atend[a["id"]] = a
    fones = {}
    if telefones:
        with open(telefones, encoding="utf-8") as f:
            for l in f:
                try:
                    r = json.loads(l)
                except ValueError:
                    continue
                fones[r["id"]] = r.get("telefone", "")
    n = 0
    with open(conversas, encoding="utf-8") as f, open(saida, "w", encoding="utf-8") as out:
        w = csv.writer(out)
        w.writerow(["protocolo", "telefone", "data", "atendente", "canal"])
        for l in f:
            try:
                b = json.loads(l)
            except ValueError:
                continue  # linha incompleta (a coleta pode estar gravando agora)
            ms = sorted(b.get("mensagens", []), key=lambda x: x.get("id", 0))
            cli = []
            for x in ms:
                if x.get("type") == "received" and x.get("origin") == "chat":
                    c = x.get("content", "")
                    cli.append((c.get("content") if isinstance(c, dict) else str(c)) or "")
            if not detectar_lead(cli):
                continue
            a = atend.get(b["id"], {})
            w.writerow([b.get("protocol") or b["id"], fones.get(b["id"], ""), a.get("created_at", ""),
                        a.get("atendente") or "SEM ATENDENTE", a.get("canal", "")])
            n += 1
    return n


# ---------------------------------------------------------------------------------------------------- cruzamento
def cruzar(chatmix, sgp, janela_dias, c_tel=None, c_data=None, c_vend=None):
    ct = achar_col(sgp, "telefone", c_tel)
    cd = achar_col(sgp, "data", c_data)
    cv = achar_col(sgp, "vendedor", c_vend)
    if not ct or not cd:
        sys.exit(f"Não achei a coluna de telefone ({ct}) ou de data ({cd}) no arquivo do SGP. "
                 f"Colunas: {list(sgp[0].keys()) if sgp else '(vazio)'}. Use --col-telefone / --col-data.")
    por_fone = defaultdict(list)
    for r in sgp:
        k = chave_telefone(r.get(ct))
        d = parse_data(r.get(cd))
        if k and d:
            por_fone[k].append((d, (r.get(cv) or "").strip() if cv else ""))
    for k in por_fone:
        por_fone[k].sort()
    datas_sgp = [dd for v in por_fone.values() for dd, _ in v]
    sgp_min = min(datas_sgp) if datas_sgp else None   # o arquivo do SGP só enxerga de sgp_min em diante
    ccm = {c: achar_col(chatmix, c) for c in ("telefone", "data", "protocolo", "canal", "vendedor")}
    cat = "atendente" if "atendente" in chatmix[0] else ccm["vendedor"]
    if not ccm["telefone"] or not ccm["data"]:
        sys.exit("O arquivo de leads do Chatmix precisa das colunas telefone e data.")
    vistos = {}
    res = []
    for r in sorted(chatmix, key=lambda x: str(x.get(ccm["data"]))):
        k = chave_telefone(r.get(ccm["telefone"]))
        d = parse_data(r.get(ccm["data"]))
        if not k or not d:
            res.append(dict(status="SEM_TELEFONE", atendente=(r.get(cat) or "SEM ATENDENTE"),
                            protocolo=r.get(ccm["protocolo"] or "protocolo", ""), data=str(r.get(ccm["data"]))[:10],
                            canal=r.get(ccm["canal"] or "canal", ""), fone=""))
            continue
        if k in vistos:  # mesma pessoa em várias conversas: vale a 1ª
            continue
        vistos[k] = True
        cand = por_fone.get(k, [])
        status, extra = "NAO_ABERTO", ""
        if sgp_min and d < sgp_min - timedelta(days=1) and not cand:
            res.append(dict(status="FORA_PERIODO", atendente=(r.get(cat) or "SEM ATENDENTE"),
                            protocolo=r.get(ccm["protocolo"] or "protocolo", ""), data=d.strftime("%d/%m/%Y"),
                            canal=r.get(ccm["canal"] or "canal", ""), fone=mascara(r.get(ccm["telefone"])),
                            extra=f"conversa anterior ao início do arquivo do SGP ({sgp_min:%d/%m/%Y})"))
            continue
        depois = [(dd, vv) for dd, vv in cand if dd >= d - timedelta(days=1)]
        if depois:
            dd, vv = depois[0]
            dif = (dd - d).total_seconds() / 86400
            status = "OK" if dif <= janela_dias else "TARDIO"
            extra = f"{dif:.1f} dias depois (SGP: {vv or 'sem vendedor'})"
        elif cand:
            status, extra = "JA_EXISTIA", f"já cadastrado em {cand[-1][0]:%d/%m/%Y}"
        res.append(dict(status=status, atendente=(r.get(cat) or "SEM ATENDENTE"),
                        protocolo=r.get(ccm["protocolo"] or "protocolo", ""), data=d.strftime("%d/%m/%Y"),
                        canal=r.get(ccm["canal"] or "canal", ""), fone=mascara(r.get(ccm["telefone"])), extra=extra))
    return res


def relatorio(res, janela, protocolos=False):
    por = defaultdict(lambda: defaultdict(int))
    nao = defaultdict(list)
    for r in res:
        por[r["atendente"]][r["status"]] += 1
        if r["status"] in ("NAO_ABERTO", "TARDIO"):
            nao[r["atendente"]].append(f"{r['protocolo']}{'*' if r['status'] == 'TARDIO' else ''}")
    L = [f"*Leads do Chatmix x SGP* (janela de {janela} dia(s) para cadastrar)", ""]
    tot = defaultdict(int)
    for at, c in sorted(por.items(), key=lambda kv: -sum(kv[1].values())):
        n = sum(c.values())
        for k, v in c.items():
            tot[k] += v
        ok = c.get("OK", 0) + c.get("JA_EXISTIA", 0)
        L.append(f"- {at}: {n} lead(s) | no SGP no prazo: {ok} | tardio: {c.get('TARDIO', 0)} | "
                 f"NÃO aberto: {c.get('NAO_ABERTO', 0)}" + (f" | sem telefone: {c['SEM_TELEFONE']}" if c.get("SEM_TELEFONE") else "")
                 + (f" | fora do período do SGP: {c['FORA_PERIODO']}" if c.get("FORA_PERIODO") else ""))
        if protocolos and nao.get(at):
            L.append("    protocolos para conferir (* = aberto com atraso): " + ", ".join(nao[at][:15])
                     + (f" e mais {len(nao[at]) - 15}" if len(nao[at]) > 15 else ""))
    n = sum(tot.values())
    L += ["", f"Total: {n} lead(s) nas conversas | NÃO abertos no SGP: {tot['NAO_ABERTO']} | abertos com atraso: {tot['TARDIO']}"]
    return "\n".join(L), por


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sgp")
    ap.add_argument("--chatmix")
    ap.add_argument("--extrair-conversas")
    ap.add_argument("--atendimentos")
    ap.add_argument("--telefones")
    ap.add_argument("--saida-chatmix", default="leads_chatmix.csv")
    ap.add_argument("--janela-dias", type=float, default=3)
    ap.add_argument("--saida", default=os.path.join(os.environ.get("RELATORIO_DIR", "relatorios"), "leads"))
    ap.add_argument("--col-telefone")
    ap.add_argument("--col-data")
    ap.add_argument("--col-vendedor")
    ap.add_argument("--telegram", action="store_true", help="manda só o resumo por atendente ao dono")
    ap.add_argument("--protocolos", action="store_true", help="inclui no resumo os protocolos não abertos (por atendente)")
    a = ap.parse_args()

    if a.extrair_conversas:
        if not a.atendimentos:
            sys.exit("--extrair-conversas precisa de --atendimentos")
        n = extrair_leads(a.extrair_conversas, a.atendimentos, a.telefones, a.saida_chatmix)
        print(f"{n} conversa(s) com intenção de compra gravadas em {a.saida_chatmix}")
        if not a.chatmix:
            a.chatmix = a.saida_chatmix
    if not (a.sgp and a.chatmix):
        sys.exit("Faltou --sgp e/ou --chatmix (ou --extrair-conversas).")
    sgp, cm = ler_tabela(a.sgp), ler_tabela(a.chatmix)
    if not sgp or not cm:
        sys.exit("Um dos arquivos está vazio.")
    res = cruzar(cm, sgp, a.janela_dias, a.col_telefone, a.col_data, a.col_vendedor)
    txt, _ = relatorio(res, a.janela_dias, a.protocolos)
    print(txt)
    os.makedirs(a.saida, exist_ok=True)
    dia = datetime.now().strftime("%Y-%m-%d")
    with open(os.path.join(a.saida, f"leads_{dia}.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["status", "atendente", "protocolo", "data", "canal", "telefone_mascarado", "obs"])
        for r in sorted(res, key=lambda x: (x["atendente"], x["status"])):
            w.writerow([r["status"], r["atendente"], r["protocolo"], r["data"], r["canal"], r.get("fone", ""), r.get("extra", "")])
    with open(os.path.join(a.saida, f"leads_{dia}.txt"), "w", encoding="utf-8") as f:
        f.write(txt + "\n")
    print(f"Detalhe (protocolo + 4 últimos dígitos): {os.path.join(a.saida, f'leads_{dia}.csv')}")
    if a.telegram:
        try:
            import comum
            print("Telegram:", "enviado ao dono." if comum.telegram_enviar(txt) else "NÃO enviado.")
        except ImportError:
            print("Telegram não enviado (comum.py não encontrado).", file=sys.stderr)


if __name__ == "__main__":
    main()
