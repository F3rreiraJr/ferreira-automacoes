#!/usr/bin/env python3
"""
Avaliação dos atendimentos do Chatmix: lê as conversas da coleta e aponta os principais erros
POR TIPO de atendimento (vendas, suporte, cobrança...) e POR ATENDENTE, com sugestão de treinamento.
Ferreira Telecom. Só biblioteca padrão. Só LÊ arquivos da coleta; não mexe no Chatmix nem no SGP.

Privacidade: usa só conversas ANONIMIZADAS (conversas.jsonl). O resultado mostra atendente (primeiro nome),
protocolos e contagens. Nunca nome, telefone, CPF ou endereço do cliente.

Como aprende (veja REGRAS e o arquivo regras_feedback.jsonl):
  - comando do bot  "regra E05 errada" / "regra E05 certa" / "regra E05 desativar" / "regra E05 ativar":
    regra marcada "errada" 2+ vezes (e mais vezes que "certa") é DESLIGADA sozinha nas próximas análises;
  - botões "Certa / Tem erro / Faltou algo" depois da análise: a frase do dono entra em auditoria_feedback.jsonl
    e aparece no topo da próxima análise como "Pedidos seus ainda sem regra", para virar regra nova.

Uso:
  python3 analisar_atendimentos.py --sem-envio            (o bot usa assim; imprime as mensagens)
  python3 analisar_atendimentos.py --dias 15 --minimo 5   (mínimo de atendimentos para listar um atendente)
Variáveis: COLETA_DIR (padrão /var/lib/relatorio-sgp/coleta15), RELATORIO_DIR (pasta do bot, feedback e saída)
"""
import argparse
import json
import os
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Fortaleza")
COLETA_DIR = os.environ.get("COLETA_DIR", "/var/lib/relatorio-sgp/coleta15")
SAIDA_DIR = os.environ.get("RELATORIO_DIR", "relatorios")
SEP = "\n\n--------\n\n"

# horário em que o cliente espera resposta (fora dele, demora não conta como erro)
HORA_INI, HORA_FIM = 7.0, 19.0
LIMITE_1A_RESPOSTA_MIN = 10
LIMITE_ESPERA_MIN = 20
LIMITE_ARRASTADO_MIN = 120
NOTA_BAIXA = 3

# ------------------------------------------------------------------ regras: id -> (nome curto, aplica a, treinamento)
TODOS = None
REGRAS = {
    "E01": ("Demorou para responder (1ª resposta)", TODOS, "Responder o cliente em até 5 minutos; se estiver ocupada, avisar que já volta."),
    "E02": ("Deixou o cliente esperando no meio da conversa", TODOS, "Não sumir: avisar 'um minuto, estou verificando' e retomar."),
    "E03": ("Sem saudação inicial", TODOS, "Começar sempre com bom dia/boa tarde/boa noite e apresentar-se."),
    "E04": ("Não se identificou (nome)", TODOS, "Dizer o próprio nome logo na primeira mensagem."),
    "E05": ("Encerrou sem despedida cordial", TODOS, "Fechar agradecendo e se colocando à disposição."),
    "E06": ("Não confirmou se resolveu / se precisa de mais algo", TODOS, "Antes de encerrar, perguntar: 'ficou alguma dúvida? posso ajudar em mais algo?'."),
    "E07": ("Cliente ficou sem resposta no fim", TODOS, "Nunca deixar a última mensagem do cliente sem retorno."),
    "E08": ("Respostas secas (uma ou duas palavras)", TODOS, "Responder em frases completas e educadas, explicando o que vai fazer."),
    "E09": ("Cliente irritado e sem empatia/pedido de desculpas", TODOS, "Reconhecer o problema ('entendo, sinto muito') antes de explicar."),
    "E10": ("Vendas: não informou plano nem valor", {"vendas"}, "Apresentar planos e valores logo que o cliente perguntar."),
    "E11": ("Vendas: não conduziu para fechar (sem pedir dados nem agendar)", {"vendas"}, "Pedir os dados e propor a data da instalação; fazer follow-up."),
    "E12": ("Cobrança: sem solução de pagamento (2ª via, Pix, prazo)", {"cobranca"}, "Sempre oferecer 2ª via/Pix e combinar uma data de pagamento."),
    "E13": ("Suporte: sem diagnóstico básico (reiniciar, luzes, cabos)", {"suporte"}, "Seguir o roteiro: luzes do equipamento, reiniciar, testar cabo e Wi-Fi."),
    "E14": ("Suporte: cliente pediu técnico e não abriu OS/visita", {"suporte", "visita"}, "Quando precisar de visita, abrir a OS, passar o protocolo e a previsão."),
    "E15": ("Linguagem informal demais (vc, blz, kkk...)", TODOS, "Escrever de forma profissional: sem abreviações e sem risadas."),
    "E16": ("Nota baixa na pesquisa de satisfação", TODOS, "Revisar a conversa com a atendente e combinar o que fazer diferente."),
    "E17": ("Atendimento arrastado (mais de 2 horas)", TODOS, "Resolver ou encaminhar mais rápido; não deixar o atendimento aberto sem retorno."),
    "E18": ("Cancelamento: não perguntou o motivo nem tentou reter", {"cancelamento"}, "Perguntar o motivo e oferecer alternativa antes de processar."),
}

# ------------------------------------------------------------------ tipos de atendimento
TIPOS = {
    "vendas": r"contrat|plano|interesse|instala[cç][aã]o nova|quero (a |ter )?internet|quanto (custa|fica|[eé])|valor do plano|cobertura|viabilidade|megas?\b|\bmb\b|assinar",
    "cobranca": r"boleto|fatura|pagamento|pagar|paguei|atras|d[eé]bito|segunda via|2.? via|\bpix\b|comprovante|vencimento|negocia|bloquead|suspens|desbloque|libera[cç][aã]o",
    "suporte": r"sem internet|sem sinal|n[aã]o (est[aá] )?(funciona|conecta|abre|carrega)|lent[ao]|caindo|cai\b|oscil|wi.?fi|roteador|senha|luz|vermelh|travando|internet (parou|ruim|fraca)|modem|ont\b",
    "cancelamento": r"cancel|encerrar (o )?contrato|desistir|quero sair",
    "visita": r"t[eé]cnico|visita|ordem de servi|\bos\b|agendar|mudan[cç]a de endere|mudar (de )?endere|trocar de lugar|retirada",
}
CLASSE_PARA_TIPO = [(r"venda|comercial|lead|contrata", "vendas"), (r"cobran|financ|boleto|fatura|pagamento", "cobranca"),
                    (r"suporte|t[eé]cnic|lent|sem internet|conex", "suporte"), (r"cancel", "cancelamento"),
                    (r"visita|instala|\bos\b|mudan", "visita")]
NOME_TIPO = {"vendas": "Vendas", "cobranca": "Cobrança/financeiro", "suporte": "Suporte técnico", "cancelamento": "Cancelamento",
             "visita": "Visita/OS/mudança", "outros": "Outros/dúvidas"}

RE_SAUDACAO = re.compile(r"\b(bom dia|boa tarde|boa noite|ol[aá]|oi)\b", re.I)
RE_IDENT = re.compile(r"(meu nome|me chamo|sou (o|a) |aqui [eé] (o|a)? ?|fala com|atendente|[-–] ?\w+$|\*\w+\*)", re.I)
RE_DESPEDIDA = re.compile(r"obrigad|disponha|qualquer (coisa|d[uú]vida)|precisar|[aà] disposi|at[eé] (mais|logo)|tenha um|bom (dia|descanso|resto)|boa (tarde|noite)|fico no aguardo|foi um prazer", re.I)
RE_CONFIRMA = re.compile(r"mais alguma|algo mais|resolv|ajudar em mais|ficou (alguma )?d[uú]vida|alguma d[uú]vida|posso ajudar (em )?mais|normaliz|funcionando|tudo certo", re.I)
RE_IRRITADO = re.compile(r"absurdo|vergonha|rid[ií]culo|p[eé]ssim|horr[ií]vel|descaso|cansad[oa]|n[aã]o aguento|ppior|ningu[eé]m (resolve|responde|atende)|toda semana|de novo|reclama|procon|anatel|cancelar|demora", re.I)
RE_EMPATIA = re.compile(r"desculp|sinto muito|lamento|compreend|entendo|pe[cç]o perd", re.I)
RE_PRECO = re.compile(r"r\$\s?\d|\d+\s?(reais|megas?|mb)\b|plano de|planos?:", re.I)
RE_PEDE_PRECO = re.compile(r"valor|pre[cç]o|quanto|plano|mensalidade", re.I)
RE_DADOS = re.compile(r"cpf|endere[cç]o|cep|ponto de refer|nome completo|data de nascimento|agend|instala[cç][aã]o (pode|fica|[eé])|vou (abrir|cadastrar|registrar)|cadastr|contrato", re.I)
RE_PAGAMENTO = re.compile(r"segunda via|2.? via|\bpix\b|c[oó]digo de barras|linha digit|link|boleto|vencimento|prazo|promessa|data (para|de) pag|at[eé] (dia|amanh|sexta|segunda)|chave", re.I)
RE_DIAGNOSTICO = re.compile(r"reinici|desligue|desligar|ligue|tomada|luz|led|cabo|roteador|teste|testar|verific|sinal|conex|senha do wi|modem|ont\b|aguarde|aparelho", re.I)
RE_PEDE_TECNICO = re.compile(r"t[eé]cnico|visita|algu[eé]m (v[aá]|venha)|mandar (algu[eé]m|t[eé]cnico)", re.I)
RE_ABRIU_OS = re.compile(r"\bos\b|ordem de servi|protocolo|agend|visita|t[eé]cnico (vai|passa|ir[aá])|encaminh|abri (um|o) chamado|chamado", re.I)
RE_INFORMAL = re.compile(r"\b(vc|vcs|tb|tbm|blz|pq|q|msm|n|nd|obg|vlw|flw|kkk+|rs+|haha+|k{2,})\b", re.I)
RE_MOTIVO = re.compile(r"motivo|por que|porque|o que (levou|aconteceu)|posso saber|qual (foi )?o problema|reten|proposta|desconto|alternativa|melhorar", re.I)

TIME_KEYS = ("created_at", "timestamp", "sent_at", "date", "datetime", "time", "updated_at")


# ------------------------------------------------------------------ leitura
def ler_jsonl(caminho):
    if not os.path.exists(caminho):
        return
    with open(caminho, encoding="utf-8") as f:
        for linha in f:
            try:
                yield json.loads(linha)
            except ValueError:
                continue  # linha incompleta: a coleta pode estar gravando agora


def hora(m):
    chaves = [k for k in TIME_KEYS if k in m] + [k for k in m if k not in TIME_KEYS and re.fullmatch(r"(?i)\w*(timestamp|created_?at|sent_?at|datetime)\w*", k)]
    for k in chaves:
        v = m.get(k)
        if v in (None, "") or isinstance(v, (dict, list)):
            continue
        try:
            if isinstance(v, (int, float)):
                v = v / 1000 if v > 1e11 else v
                return datetime.fromtimestamp(v, TZ)
            d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
            return d.astimezone(TZ) if d.tzinfo else d.replace(tzinfo=timezone.utc).astimezone(TZ)
        except (ValueError, OSError):
            continue
    return None


def texto_msg(m):
    c = m.get("content")
    t = c.get("content") if isinstance(c, dict) else c
    return t.strip() if isinstance(t, str) and not re.fullmatch(r"\[\w*\]", t.strip()) else ""


def papel(m):
    """'cliente', 'humano' (atendente) ou 'auto' (automação/robô)."""
    if m.get("type") == "received":
        return "cliente"
    if m.get("type") == "sent":
        return "auto" if re.search(r"auto|bot|flow|campaign|api|system|trigger", str(m.get("origin") or ""), re.I) else "humano"
    return "auto"


def util(d):
    """Dentro do horário em que o cliente espera resposta (seg-sáb, HORA_INI-HORA_FIM)?"""
    return d is not None and d.weekday() < 6 and HORA_INI <= d.hour + d.minute / 60 < HORA_FIM


def tipo_do_atendimento(atend, cli):
    for nome in atend.get("classificacoes") or []:
        for rx, t in CLASSE_PARA_TIPO:
            if re.search(rx, str(nome), re.I):
                return t
    junto = " ".join(cli)
    pontos = {t: len(re.findall(rx, junto, re.I)) for t, rx in TIPOS.items()}
    # cancelamento e cobrança têm prioridade sobre vendas quando aparecem
    melhor = max(pontos, key=lambda t: (pontos[t], t != "vendas"))
    return melhor if pontos[melhor] else "outros"


# ------------------------------------------------------------------ avaliação de uma conversa
def avaliar(atend, conv):
    ms = sorted(conv.get("mensagens", []), key=lambda x: x.get("id", 0))
    seq = [(papel(m), texto_msg(m), hora(m)) for m in ms]
    cli = [t for p, t, _ in seq if p == "cliente" and t]
    hum = [(t, h) for p, t, h in seq if p == "humano" and t]
    if not cli or len(hum) < 1:
        return None  # sem cliente falando ou sem atendente humano
    tipo = tipo_do_atendimento(atend, cli)
    erros, extra = set(), {}
    junto_h = " ".join(t for t, _ in hum)

    # tempos
    primeiro_cli = next((h for p, t, h in seq if p == "cliente" and h), None)
    primeiro_hum = next((h for t, h in hum if h), None)
    if primeiro_cli and primeiro_hum and util(primeiro_cli):
        m1 = (primeiro_hum - primeiro_cli).total_seconds() / 60
        extra["t1"] = max(m1, 0)
        if m1 > LIMITE_1A_RESPOSTA_MIN:
            erros.add("E01")
    # esperas no meio: mensagem do cliente seguida (depois) de resposta humana
    pend = None
    for p, t, h in seq:
        if h is None:
            continue
        if p == "cliente" and pend is None:
            pend = h
        elif p == "humano" and pend is not None:
            if util(pend) and (h - pend).total_seconds() / 60 > LIMITE_ESPERA_MIN and pend != primeiro_cli:
                erros.add("E02")
            pend = None
    # forma
    if not RE_SAUDACAO.search(hum[0][0]):
        erros.add("E03")
    if not any(RE_IDENT.search(t) for t, _ in hum[:3]):
        erros.add("E04")
    ultimas = " ".join(t for t, _ in hum[-2:])
    if not RE_DESPEDIDA.search(ultimas):
        erros.add("E05")
    if not RE_CONFIRMA.search(junto_h):
        erros.add("E06")
    ordem = [p for p, t, _ in seq if p in ("cliente", "humano") and t]
    if ordem and ordem[-1] == "cliente" and len(cli[-1].split()) >= 4 and "?" in cli[-1]:
        erros.add("E07")
    curtas = sum(1 for t, _ in hum if len(t.split()) <= 2)
    if len(hum) >= 4 and curtas / len(hum) >= 0.6:
        erros.add("E08")
    if any(RE_IRRITADO.search(t) for t in cli) and not RE_EMPATIA.search(junto_h):
        erros.add("E09")
    # por tipo
    cli_j = " ".join(cli)
    if tipo == "vendas":
        if RE_PEDE_PRECO.search(cli_j) and not RE_PRECO.search(junto_h):
            erros.add("E10")
        if not RE_DADOS.search(junto_h):
            erros.add("E11")
    if tipo == "cobranca" and not RE_PAGAMENTO.search(junto_h):
        erros.add("E12")
    if tipo == "suporte" and not RE_DIAGNOSTICO.search(junto_h):
        erros.add("E13")
    if tipo in ("suporte", "visita") and RE_PEDE_TECNICO.search(cli_j) and not RE_ABRIU_OS.search(junto_h):
        erros.add("E14")
    if sum(len(RE_INFORMAL.findall(t)) for t, _ in hum) >= 3:
        erros.add("E15")
    notas = [s.get("nota") for s in atend.get("pesquisas") or [] if isinstance(s.get("nota"), (int, float))]
    if notas and min(notas) <= NOTA_BAIXA:
        erros.add("E16")
    try:
        ini = datetime.fromisoformat(str(atend.get("created_at")).replace("Z", "+00:00"))
        fim = datetime.fromisoformat(str(atend.get("closed_at")).replace("Z", "+00:00"))
        if (fim - ini) > timedelta(minutes=LIMITE_ARRASTADO_MIN):
            erros.add("E17")
    except (ValueError, TypeError):
        pass
    if tipo == "cancelamento" and not RE_MOTIVO.search(junto_h):
        erros.add("E18")
    extra["notas"] = notas
    return tipo, erros, extra


# ------------------------------------------------------------------ feedback e regras desligadas
def estado_regras():
    """regra -> 'ativa' | 'desligada' (por feedback). Lê regras_feedback.jsonl (bot)."""
    certa, errada, forcado = Counter(), Counter(), {}
    for r in ler_jsonl(os.path.join(SAIDA_DIR, "regras_feedback.jsonl")):
        k, v = str(r.get("regra", "")).upper(), r.get("voto")
        if v == "certa":
            certa[k] += 1
        elif v == "errada":
            errada[k] += 1
        elif v in ("desativar", "ativar"):
            forcado[k] = v
            if v == "ativar":
                errada[k] = 0  # recomeça
    est = {}
    for k in REGRAS:
        if forcado.get(k) == "desativar" or (errada[k] >= 2 and errada[k] > certa[k] * 2 and forcado.get(k) != "ativar"):
            est[k] = "desligada"
        else:
            est[k] = "ativa"
    return est, certa, errada


def pedidos_pendentes(n=5):
    quando, itens = None, []
    for r in ler_jsonl(os.path.join(SAIDA_DIR, "auditoria_feedback.jsonl")):
        if r.get("avaliacao") in ("erro", "falta") and r.get("nota"):
            itens.append(str(r["nota"])[:200])
    return itens[-n:]


# ------------------------------------------------------------------ relatório
def pct(a, b):
    return f"{100 * a / b:.0f}%" if b else "-"


def principais(contagem, base, ativas, k=5):
    itens = [(c, n) for c, n in contagem.most_common() if ativas.get(c) == "ativa"]
    return itens[:k]


def montar(dias, minimo):
    atend = {}
    for a in ler_jsonl(os.path.join(COLETA_DIR, "atendimentos.jsonl")):
        atend[a.get("id")] = a
    corte = datetime.now(TZ) - timedelta(days=dias)
    por_tipo, por_at = defaultdict(list), defaultdict(list)
    sem_conversa = so_auto = 0
    vistos = set()
    for conv in ler_jsonl(os.path.join(COLETA_DIR, "conversas.jsonl")):
        a = atend.get(conv.get("id"))
        if not a or conv.get("id") in vistos:
            continue
        vistos.add(conv.get("id"))
        try:
            if datetime.fromisoformat(str(a.get("created_at")).replace("Z", "+00:00")).astimezone(TZ) < corte:
                continue
        except (ValueError, TypeError):
            pass
        r = avaliar(a, conv)
        if r is None:
            so_auto += 1
            continue
        tipo, erros, extra = r
        reg = {"prot": a.get("protocol") or a.get("id"), "erros": erros, "extra": extra, "atendente": a.get("atendente") or "SEM ATENDENTE", "tipo": tipo}
        por_tipo[tipo].append(reg)
        por_at[reg["atendente"]].append(reg)
    sem_conversa = len([i for i in atend if i not in vistos])
    return atend, por_tipo, por_at, so_auto, sem_conversa


def aplicavel(regra, tipo):
    ap = REGRAS[regra][1]
    return ap is None or tipo in ap


def linha_erros(regs, ativas, media_equipe=None, k=5, exemplos=True):
    """Top erros de um grupo de atendimentos; marca com ⚠ o que passa de 1,5x a taxa da equipe."""
    cont, ex = Counter(), defaultdict(list)
    base = Counter()
    for r in regs:
        for c in REGRAS:
            if aplicavel(c, r["tipo"]):
                base[c] += 1
        for e in r["erros"]:
            cont[e] += 1
            if len(ex[e]) < 3:
                ex[e].append(str(r["prot"]))
    linhas = []
    for c, n in principais(cont, base, ativas, k):
        taxa = n / base[c] if base[c] else 0
        alerta = " ⚠" if media_equipe and media_equipe.get(c) and taxa >= 1.5 * media_equipe[c] and n >= 3 else ""
        txt = f"• {c} {REGRAS[c][0]}: {n} de {base[c]} ({pct(n, base[c])}){alerta}"
        if exemplos and ex[c]:
            txt += f"\n   ex.: {', '.join(ex[c])}"
        linhas.append(txt)
    return linhas


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dias", type=int, default=15)
    ap.add_argument("--minimo", type=int, default=5)
    ap.add_argument("--sem-envio", action="store_true")
    args = ap.parse_args()

    if not os.path.exists(os.path.join(COLETA_DIR, "conversas.jsonl")):
        sys.exit("A coleta das conversas ainda não gerou arquivos. Inicie com: bash /opt/relatorio-sgp/iniciar_coleta.sh 15 (como root).")
    ativas, certa, errada = estado_regras()
    atend, por_tipo, por_at, so_auto, sem_conv = montar(args.dias, args.minimo)
    todos = [r for lst in por_tipo.values() for r in lst]
    if not todos:
        sys.exit("Ainda não há conversas com atendente humano na coleta. Aguarde a coleta baixar mais conversas.")
    base_eq, cont_eq = Counter(), Counter()
    for r in todos:
        for c in REGRAS:
            if aplicavel(c, r["tipo"]):
                base_eq[c] += 1
        for e in r["erros"]:
            cont_eq[e] += 1
    taxa_eq = {c: cont_eq[c] / base_eq[c] for c in REGRAS if base_eq[c]}
    t1s = [r["extra"]["t1"] for r in todos if "t1" in r["extra"]]
    notas = [n for r in todos for n in r["extra"].get("notas", [])]

    msgs = []
    # 1) visão geral
    L = [f"AVALIAÇÃO DOS ATENDIMENTOS (últimos {args.dias} dias)",
         f"{len(todos)} atendimentos avaliados com atendente humano. Ainda sem conversa baixada: {sem_conv}. Só automação: {so_auto}."]
    if t1s:
        L.append(f"1ª resposta: média de {statistics.mean(t1s):.0f} min; mediana {statistics.median(t1s):.0f} min.")
    if notas:
        L.append(f"Nota média da pesquisa: {statistics.mean(notas):.1f} ({len(notas)} respostas).")
    L.append("\nErros mais comuns da equipe toda:")
    L += linha_erros(todos, ativas, None, 5, exemplos=False)
    desl = [c for c, s in ativas.items() if s == "desligada"]
    if desl:
        L.append("\nRegras desligadas por feedback: " + ", ".join(desl))
    pend = pedidos_pendentes()
    if pend:
        L.append("\nPedidos seus ainda sem regra (vão virar regra nova):")
        L += [f"- {p}" for p in pend]
    msgs.append("\n".join(L))

    # 2) por tipo
    for tipo in ("vendas", "suporte", "cobranca", "cancelamento", "visita", "outros"):
        regs = por_tipo.get(tipo)
        if not regs:
            continue
        L = [f"TIPO: {NOME_TIPO[tipo].upper()} ({len(regs)} atendimentos)"]
        linhas = linha_erros(regs, ativas, taxa_eq, 5)
        L += linhas or ["• Nenhum erro frequente encontrado."]
        top = [l.split()[1] for l in linhas if l.startswith("•")][:3]
        if top:
            L.append("\nTreinar:")
            L += [f"- {REGRAS[c][2]}" for c in top]
        msgs.append("\n".join(L))

    # 3) por atendente
    L = [f"POR ATENDENTE (mínimo {args.minimo} atendimentos; ⚠ = acima de 1,5x a média da equipe)"]
    blocos = []
    for nome, regs in sorted(por_at.items(), key=lambda kv: -len(kv[1])):
        if len(regs) < args.minimo:
            continue
        tipos = Counter(r["tipo"] for r in regs)
        t1 = [r["extra"]["t1"] for r in regs if "t1" in r["extra"]]
        nt = [n for r in regs for n in r["extra"].get("notas", [])]
        cab = f"{nome.upper()}: {len(regs)} atend. (" + ", ".join(f"{NOME_TIPO[t].split('/')[0].lower()} {n}" for t, n in tipos.most_common(3)) + ")"
        if t1:
            cab += f"; 1ª resposta {statistics.mean(t1):.0f} min"
        if nt:
            cab += f"; nota {statistics.mean(nt):.1f}"
        blocos.append("\n".join([cab] + linha_erros(regs, ativas, taxa_eq, 5)))
    if not blocos:
        blocos = ["Nenhum atendente com atendimentos suficientes ainda."]
    cab_at = L[0]
    atual = cab_at + "\n\n"
    for b in blocos:
        if len(atual) + len(b) > 3300 and atual.strip() != cab_at:
            msgs.append(atual.strip())
            atual = "POR ATENDENTE (continuação)\n\n"
        atual += b + "\n\n"
    if atual.strip():
        msgs.append(atual.strip())
    msgs.append("COMO AJUSTAR: se uma regra estiver errada, escreva 'regra E05 errada' (ou 'certa'). "
                "Com 2 votos 'errada' ela se desliga sozinha. Para ligar de novo: 'regra E05 ativar'. "
                "Para pedir algo novo, use os botões abaixo e escreva o que faltou.")

    # salva o relatório completo (só protocolos e contagens)
    os.makedirs(SAIDA_DIR, exist_ok=True)
    dia = datetime.now(TZ).strftime("%Y%m%d")
    caminho = os.path.join(SAIDA_DIR, f"analise_atendimentos_{dia}.txt")
    with open(caminho, "w", encoding="utf-8") as f:
        f.write(SEP.join(msgs))
    print(SEP.join(msgs))
    print(f"\n\nSalvo em {caminho}")
    # pede o feedback (botões) — só quando roda sem --sem-envio ou pelo bot
    return dia


if __name__ == "__main__":
    main()
