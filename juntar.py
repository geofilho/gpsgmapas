#!/usr/bin/env python3
"""
Junta as partes regiao-*.json num índice só (indice.json), lido pelo app GPSG.

Uso: juntar.py PASTA_DAS_PARTES SAIDA [INDICE_ANTERIOR]
Estados que não vieram nesta geração (região que falhou) continuam com os dados do índice anterior.
Também escreve SAIDA.manter: "uf arquivo" de cada arquivo em uso, para apagar os que sobraram.
"""
import datetime
import glob
import json
import os
import sys

pasta, saida = sys.argv[1], sys.argv[2]
anterior = sys.argv[3] if len(sys.argv) > 3 else None
estados = {}
for arq in sorted(glob.glob(f"{pasta}/**/regiao-*.json", recursive=True)):
    with open(arq, encoding="utf-8") as f:
        for e in json.load(f)["estados"]:
            estados[e["uf"]] = e
novos = len(estados)
if anterior and os.path.exists(anterior):
    try:
        with open(anterior, encoding="utf-8") as f:
            for e in json.load(f).get("estados", []):
                if e["uf"] not in estados:
                    estados[e["uf"]] = e
                    print(f"{e['uf']}: mantido da geração anterior")
    except Exception as ex:
        print(f"índice anterior ilegível: {ex}")
lista = sorted(estados.values(), key=lambda e: e["nome"])
indice = {
    "versao": 1,
    "data": datetime.date.today().isoformat(),
    "fonte": "© colaboradores do OpenStreetMap (ODbL), recortes do Geofabrik",
    "estados": lista,
}
with open(saida, "w", encoding="utf-8") as f:
    json.dump(indice, f, ensure_ascii=False)
with open(saida + ".manter", "w", encoding="utf-8") as f:
    for e in lista:
        f.write(f"{e['uf'].lower()} {e['arquivo']}\n")
        if e.get("arquivo_cidades"):
            f.write(f"{e['uf'].lower()} {e['arquivo_cidades']}\n")
print(f"{len(lista)} estados ({novos} desta geração), {sum(len(e['cidades']) for e in lista)} cidades")
