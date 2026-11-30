"""Abastecimento: totais por veículo e mês, lidos das notas fiscais e fotos do Drive em 30/11/2026.
Só totais (sem nota individual, sem placa, CPF ou CNPJ). Atualizado à mão quando o dono pede (o painel não acessa o Drive).
Linha: (mês, empresa, veículo, combustível, nº de abastecimentos, litros, R$)."""
LINHAS = [
    ('2026-06', 'Telecom', 'Siena', 'Gasolina aditivada', 2, 73.21, 506.04),
    ('2026-06', 'Telecom', 'Uno branco', 'Gasolina aditivada', 1, 41.38, 283.01),
    ('2026-06', 'Telecom', 'Uno prata', 'Gasolina aditivada', 1, 37.99, 259.82),
    ('2026-06', 'Telecom', 'Moto', 'Gasolina aditivada', 1, 10.02, 70.03),
    ('2026-07', 'Telecom', 'Strada', 'Gasolina aditivada', 3, 43.54, 300.0),
    ('2026-07', 'Telecom', 'Siena', 'Gasolina aditivada', 1, 40.53, 279.23),
    ('2026-07', 'Telecom', 'Uno branco', 'Gasolina aditivada', 2, 75.93, 527.1),
    ('2026-07', 'Telecom', 'Uno prata', 'Gasolina aditivada', 2, 64.29, 440.05),
    ('2026-07', 'Telecom', 'Moto', 'Gasolina aditivada', 1, 12.77, 88.0),
    ('2026-09', 'Telecom', 'Hilux', 'Diesel S10', 2, 134.27, 1010.01),
    ('2026-09', 'Telecom', 'Strada', 'Gasolina aditivada', 5, 143.99, 950.0),
    ('2026-09', 'Telecom', 'Siena', 'Gasolina aditivada', 2, 76.91, 512.07),
    ('2026-09', 'Telecom', 'Uno prata', 'Gasolina aditivada', 2, 72.82, 479.08),
    ('2026-09', 'Telecom', 'Uno branco', 'Gasolina aditivada', 1, 37.86, 251.01),
    ('2026-09', 'Telecom', 'Moto', 'Gasolina aditivada', 1, 9.57, 64.0),
    ('2026-08', 'Telecom', 'Strada', 'Gasolina aditivada', 5, 126.39, 850.04),
    ('2026-08', 'Telecom', 'Siena', 'Gasolina aditivada', 3, 113.35, 764.09),
    ('2026-08', 'Telecom', 'Uno branco', 'Gasolina aditivada', 4, 131.34, 876.04),
    ('2026-08', 'Telecom', 'Uno prata', 'Gasolina aditivada', 2, 66.79, 445.27),
    ('2026-08', 'Telecom', 'Hilux', 'Diesel S10', 3, 194.81, 1359.14),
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
]
# Quilometragem lida nas fotos do painel: (mês, veículo) -> (km inicial, km final, litros abastecidos depois da 1ª leitura)
# km/l = (km final - km inicial) / litros. É uma ESTIMATIVA: os abastecimentos são em valor fixo (não é tanque cheio).
KM = {
    ('2026-06', 'Siena'): (193149, 193410, 35.2),
    ('2026-07', 'Strada'): (145644, 145745, 14.51),
    ('2026-07', 'Uno branco'): (149543, 149860, 36.29),
    ('2026-07', 'Uno prata'): (140651, 141007, 32.06),
    ("2026-09", "Strada"): (146665, 147229, 113.38),
    ("2026-09", "Siena"): (194854, 195129, 36.33),
    ("2026-09", "Uno prata"): (142028, 142408, 35.90),
    ("2026-08", "Siena"): (194021, 194553, 72.90),
    ("2026-08", "Uno branco"): (150112, 150777, 91.63),
    ("2026-10", "Strada"): (147416, 147718, 54.71),
    ("2026-10", "Siena"): (195389, 195662, 34.41),
    ("2026-10", "Uno branco"): (151339, 151637, 42.66),
    ("2026-10", "Uno prata"): (142777, 143187, 38.87),
    ("2026-11", "Strada"): (148025, 148184, 96.00),
    ("2026-11", "Siena"): (195970, 196205, 27.06),
    ("2026-11", "Uno branco"): (151971, 152276, 36.81),
    ("2026-11", "Uno prata"): (143591, 144053, 40.00),
}

# Observações por (mês, empresa) mostradas no painel
OBS = {
    ('2026-06', 'Telecom'): 'Junho: a pasta só tem notas de Siena, Uno branco, Uno prata e Moto (nenhuma de Strada ou Hilux). Se faltou nota, o total está menor que o real.',
    ('2026-07', 'Telecom'): 'Julho: só 1 abastecimento do Siena e nenhum da Hilux nas notas da pasta. Se faltou nota, o total está menor que o real.',
    ("2026-09", "Telecom"): "Na pasta de setembro também há notas de Retro e Trator (máquinas): ficaram de fora, são da Locações. Uno branco e Hilux com uma foto de quilometragem só, sem como calcular km/l.",
    ("2026-08", "Telecom"): "Sem abastecimento de Moto na pasta de agosto. Strada: a foto de 25/08 mostra o trip e não o total, então não deu para calcular km/l. Uno prata e Hilux sem foto de quilometragem.",
    ("2026-10", "Telecom"): "Notas da pasta somam R$ 2.893,69; o Pix pago ao posto em 31/10 foi R$ 3.398,71 (diferença de R$ 505,02: pode faltar nota na pasta).",
    ("2026-11", "Telecom"): "Mês em andamento (notas até 30/11). ATENÇÃO Strada: 4 abastecimentos de R$ 200 (32 L cada) e só 159 km rodados entre 09/11 e 30/11 (cerca de 1,7 km/l). Vale conferir.",
}
ATUALIZADO = "30/11/2026"
