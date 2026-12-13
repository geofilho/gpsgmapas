"""Conta as linhas de ônibus do OpenStreetMap numa área (só para análise; não gera nem publica mapas).

Uso: python ferramentas/contar_linhas.py area.osm.pbf

Mostra: quantos pontos de ônibus existem, quantos têm as linhas no próprio ponto (route_ref), quantas linhas de ônibus
(relações type=route, route=bus) existem, com nome e sentido, e quantos pontos fazem parte de alguma linha desenhada.
"""
import sys
from collections import Counter, defaultdict

import osmium

RUAS_EXEMPLO = ("virgílio várzea", "virgilio varzea", "josé carlos daux", "jose carlos daux", "joão paulo", "joao paulo")


class Leitor(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.pontos = {}          # id do nó -> (nome, route_ref)
        self.linhas = []          # (ref, nome, de, para, operador, nº de paradas, ids das paradas)
        self.rotas_mestre = 0

    def node(self, n):
        t = n.tags
        if t.get("highway") == "bus_stop" or (t.get("public_transport") == "platform" and t.get("bus") == "yes"):
            self.pontos[n.id] = (t.get("name", ""), t.get("route_ref", ""))

    def relation(self, r):
        t = r.tags
        if t.get("type") == "route_master" and t.get("route_master") == "bus":
            self.rotas_mestre += 1
        if t.get("type") == "route" and t.get("route") == "bus":
            paradas = [m.ref for m in r.members if m.type == "n" and (m.role.startswith("stop") or m.role.startswith("platform"))]
            self.linhas.append((t.get("ref", ""), t.get("name", ""), t.get("from", ""), t.get("to", ""), t.get("operator", ""), len(paradas), paradas))


def main():
    h = Leitor()
    h.apply_file(sys.argv[1])
    total = len(h.pontos)
    com_ref = sum(1 for _, (_, ref) in h.pontos.items() if ref)
    em_linha = defaultdict(set)
    for ref, nome, de, para, op, n, paradas in h.linhas:
        for p in paradas:
            em_linha[p].add(ref or nome)
    pontos_em_linha = sum(1 for p in h.pontos if p in em_linha)
    print(f"Pontos de ônibus: {total}")
    print(f"  com as linhas no próprio ponto (route_ref): {com_ref}")
    print(f"  que fazem parte de alguma linha desenhada: {pontos_em_linha}")
    print(f"Linhas de ônibus desenhadas (cada sentido conta uma): {len(h.linhas)}; agrupamentos de linha (route_master): {h.rotas_mestre}")
    print(f"  com número (ref): {sum(1 for l in h.linhas if l[0])}; com sentido (from/to): {sum(1 for l in h.linhas if l[2] and l[3])}")
    print(f"  sem nenhuma parada marcada: {sum(1 for l in h.linhas if l[5] == 0)}")
    ops = Counter(l[4] or "(sem operador)" for l in h.linhas)
    print("Operadores:", ", ".join(f"{k}: {v}" for k, v in ops.most_common(8)))
    print("\nExemplos de linhas:")
    for ref, nome, de, para, op, n, _ in sorted(h.linhas, key=lambda l: (l[0], l[1]))[:40]:
        print(f"  {ref or '-'} | {nome or '-'} | de {de or '?'} para {para or '?'} | {n} paradas")
    print("\nPontos nas rodovias do norte da ilha (exemplos):")
    k = 0
    for pid, (nome, ref) in h.pontos.items():
        if any(r in nome.lower() for r in RUAS_EXEMPLO):
            linhas = sorted(em_linha.get(pid, []))
            print(f"  {nome} | route_ref: {ref or '-'} | linhas desenhadas: {', '.join(linhas) if linhas else '-'}")
            k += 1
            if k >= 40:
                break


if __name__ == "__main__":
    main()
