"""Abastecimento: totais por veículo e mês, lidos das notas fiscais e fotos do Drive em 30/11/2026.
Só totais (sem nota individual, sem placa, CPF ou CNPJ). Atualizado à mão quando o dono pede (o painel não acessa o Drive).
Linha: (mês, empresa, veículo, combustível, nº de abastecimentos, litros, R$)."""
LINHAS = [
    ('2026-10', 'Telecom', 'CB300', 'Gasolina aditivada', 1, 11.96, 80.01),
    ('2026-10', 'Telecom', 'Uno branco', 'Gasolina aditivada', 2, 80.48, 523.05),
    ('2026-10', 'Telecom', 'Hilux', 'Diesel S10', 1, 65.39, 510.01),
    ('2026-10', 'Telecom', 'Uno prata', 'Gasolina aditivada', 2, 78.48, 511.03),
    ('2026-10', 'Telecom', 'Strada', 'Gasolina aditivada', 4, 116.2, 750.0),
    ('2026-10', 'Telecom', 'Siena', 'Gasolina aditivada', 2, 70.21, 454.58),
    ('2026-10', 'Telecom', 'Moto', 'Gasolina aditivada', 1, 9.72, 65.01),
    ('2026-11', 'Telecom', 'Astra', 'Gasolina aditivada', 1, 36.0, 225.0),
    ('2026-11', 'Telecom', 'Moto', 'Gasolina aditivada', 1, 10.41, 65.04),
    ('2026-11', 'Telecom', 'Uno prata', 'Gasolina aditivada', 2, 83.36, 521.0),
    ('2026-11', 'Telecom', 'Uno branco', 'Gasolina aditivada', 2, 80.41, 502.53),
    ('2026-11', 'Telecom', 'Strada', 'Gasolina aditivada', 4, 128.0, 800.0),
    ('2026-11', 'Telecom', 'Siena', 'Gasolina aditivada', 2, 63.34, 399.13),
    ('2026-11', 'Locações', 'Diesel (máquinas)', 'Diesel S10', 14, 1488.22, 10923.38),
    ('2026-10', 'Locações', 'Diesel (máquinas)', 'Diesel S10', 8, 828.66, 6445.19),
]
# Observações por (mês, empresa) mostradas no painel
OBS = {
    ("2026-10", "Telecom"): "Notas da pasta somam R$ 2.893,69; o Pix pago ao posto em 31/10 foi R$ 3.398,71 (diferença de R$ 505,02: pode faltar nota na pasta).",
    ("2026-10", "Locações"): "Total da nota fiscal mensal do posto (8 cupons). Na pasta há 7 fotos de nota, 2 em HEIC; os litros por máquina não aparecem nas notas.",
    ("2026-11", "Telecom"): "Mês em andamento (notas até 30/11).",
    ("2026-11", "Locações"): "Mês em andamento (notas até 28/11). As notas não dizem qual máquina abasteceu.",
}
ATUALIZADO = "30/11/2026"
