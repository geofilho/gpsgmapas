#!/usr/bin/env python3
"""Junta as partes regiao-*.json num índice só (indice.json), lido pelo app GPSG."""
import datetime
import glob
import json
import sys

pasta, saida = sys.argv[1], sys.argv[2]
estados = []
for arq in sorted(glob.glob(f"{pasta}/**/regiao-*.json", recursive=True)):
    with open(arq, encoding="utf-8") as f:
        estados += json.load(f)["estados"]
estados.sort(key=lambda e: e["nome"])
indice = {
    "versao": 1,
    "data": datetime.date.today().isoformat(),
    "fonte": "© colaboradores do OpenStreetMap (ODbL), recortes do Geofabrik",
    "estados": estados,
}
with open(saida, "w", encoding="utf-8") as f:
    json.dump(indice, f, ensure_ascii=False)
print(f"{len(estados)} estados, {sum(len(e['cidades']) for e in estados)} cidades")
