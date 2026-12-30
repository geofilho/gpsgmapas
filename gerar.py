#!/usr/bin/env python3
"""
Gera os mapas do GPSG a partir de um recorte do OpenStreetMap (.osm.pbf ou .osm).

Para cada estado da região:
  estado-XX.db.gz   mapa do estado inteiro (SQLite comprimido)
  cidades-XX.bin    os mapas de todas as cidades, um atrás do outro (cada um é um SQLite comprimido);
                    o índice diz onde cada cidade começa, e o app baixa só o pedaço dela
  regiao-NOME.json  parte do índice com os estados e cidades desta região

Uso: gerar.py ARQUIVO.osm.pbf NOME_DA_REGIAO PASTA_DE_SAIDA [SUFIXO]

SUFIXO (ex.: r12) entra no nome dos arquivos. Cada geração tem nomes próprios, então a lista antiga
continua apontando para arquivos que existem até a lista nova ser publicada.
"""
import array
import gzip
import json
import math
import os
import sqlite3
import sys
import tempfile
import unicodedata

import numpy as np
import osmium
import shapely
import shapely.wkb

# 2: tabelas nos, ruas e arestas (malha para rotas a pé sem internet).
# 3: sem a tabela trechos (as ruas com nome saem das arestas, sem repetir); pontos do meio simplificados
#    (tolerância de 1 m) e cada aresta em todas as células que ela cruza.
# 4: faixas.detalhes (piso tátil, ilha, guia rebaixada ou alta), tabela obstaculos (barreiras nas vias a pé)
#    e arestas.calcada (de que lado a rua tem calçada). Colunas e tabela novas: o app antigo continua lendo o resto.
# 5: tabela contornos (a beirada dos lugares grandes, simplificada), para medir a distância até a beirada e não até o meio.
# 6: locais.etiquetas com o endereço (addr:street e addr:housenumber), quando o mapa tem: a rota chega pela rua do endereço.
# 7: tabela enderecos (rua, número e posição de cada casa ou prédio com número no mapa), para o Onde estou dizer o número sem internet.
# 8: tabela predios (a beirada dos prédios grandes, mesmo sem nome), para saber que lojas ficam no mesmo prédio.
VERSAO_FORMATO = 8

# Prédio: só os de pelo menos esta área (metros quadrados): terminais, shoppings, hospitais, mercados grandes.
PREDIO_MIN_M2 = 1000.0

# Contorno: só de lugares com pelo menos esta diagonal (metros); simplificado com esta tolerância; no máximo tantos pontos.
CONTORNO_MIN_M = 15.0
CONTORNO_TOL_M = 2.0
CONTORNO_MAX_PONTOS = 40

REGIOES = {
    "norte": ["AC", "AP", "AM", "PA", "RO", "RR", "TO"],
    "nordeste": ["AL", "BA", "CE", "MA", "PB", "PE", "PI", "RN", "SE"],
    "centro-oeste": ["DF", "GO", "MT", "MS"],
    "sudeste": ["ES", "MG", "RJ", "SP"],
    "sul": ["PR", "RS", "SC"],
}
NOME_REGIAO = {"norte": "Norte", "nordeste": "Nordeste", "centro-oeste": "Centro-Oeste", "sudeste": "Sudeste", "sul": "Sul"}
NOME_UF = {
    "AC": "Acre", "AL": "Alagoas", "AP": "Amapá", "AM": "Amazonas", "BA": "Bahia", "CE": "Ceará",
    "DF": "Distrito Federal", "ES": "Espírito Santo", "GO": "Goiás", "MA": "Maranhão", "MT": "Mato Grosso",
    "MS": "Mato Grosso do Sul", "MG": "Minas Gerais", "PA": "Pará", "PB": "Paraíba", "PR": "Paraná",
    "PE": "Pernambuco", "PI": "Piauí", "RJ": "Rio de Janeiro", "RN": "Rio Grande do Norte",
    "RS": "Rio Grande do Sul", "RO": "Rondônia", "RR": "Roraima", "SC": "Santa Catarina", "SP": "São Paulo",
    "SE": "Sergipe", "TO": "Tocantins",
}
# Dois primeiros dígitos do código IBGE do município = estado.
UF_IBGE = {
    "11": "RO", "12": "AC", "13": "AM", "14": "RR", "15": "PA", "16": "AP", "17": "TO", "21": "MA", "22": "PI",
    "23": "CE", "24": "RN", "25": "PB", "26": "PE", "27": "AL", "28": "SE", "29": "BA", "31": "MG", "32": "ES",
    "33": "RJ", "35": "SP", "41": "PR", "42": "SC", "43": "RS", "50": "MS", "51": "MT", "52": "GO", "53": "DF",
}

# Etiquetas guardadas de cada local; o app decide o grupo e o tipo falado a partir delas.
CHAVES_LOCAL = ("amenity", "shop", "tourism", "leisure", "healthcare", "office", "highway", "railway", "religion",
                "public_transport", "aeroway", "bus", "sport", "bridge", "addr:street", "addr:housenumber",
                "craft", "emergency", "club", "historic", "natural", "place", "man_made", "building")
RUAS = {
    "motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential", "living_street",
    "pedestrian", "service", "road", "motorway_link", "trunk_link", "primary_link", "secondary_link",
    "tertiary_link", "footway", "path", "steps",
}
# Malha para rotas a pé (sem internet): vias por onde se anda.
VIAS_PE = (RUAS - {"motorway", "motorway_link"}) | {"cycleway", "track", "corridor", "bridleway"}
# Tipo de cada aresta: 0 rua, 1 calçada ou caminho, 2 escada, 3 travessia (faixa), 4 passarela, 5 rodovia grande,
# 6 rua com nome por onde não se anda (via expressa, particular): serve só para o nome da rua, não para rotas a pé.
CAMINHOS = {"footway", "path", "pedestrian", "cycleway", "track", "corridor", "bridleway"}


def e_via_pe(t):
    hw = t.get("highway")
    if hw not in VIAS_PE or t.get("area") == "yes":
        return False
    foot = t.get("foot")
    if foot == "no":
        return False
    if t.get("access") in ("no", "private") and foot not in ("yes", "designated", "permissive"):
        return False
    return True


def tipo_via(t):
    hw = t.get("highway")
    if hw in PASSARELA and t.get("bridge") not in (None, "no"):
        return 4
    if hw == "steps":
        return 2
    if hw in CAMINHOS:
        return 3 if t.get("footway") == "crossing" or t.get("path") == "crossing" else 1
    if hw in ("trunk", "trunk_link"):
        return 5
    return 0


class ContaNos(osmium.SimpleHandler):
    """Primeira leitura: quantas vias a pé passam em cada nó (para achar as esquinas da malha)."""
    def __init__(self):
        super().__init__()
        self.refs = array.array("q")

    def way(self, w):
        if not e_via_pe(w.tags):
            return
        nos = [n.ref for n in w.nodes]
        if len(nos) < 2:
            return
        self.refs.extend(nos)
        # As pontas contam duas vezes: viram nós da malha mesmo sem cruzar nada.
        self.refs.append(nos[0]); self.refs.append(nos[-1])


FERROVIA = {"station", "halt", "subway_entrance", "tram_stop"}
AEROPORTO = {"aerodrome", "terminal"}
# Margem em volta da cidade (graus, ~300 m), para os avisos na divisa funcionarem.
MARGEM_CIDADE = 0.003


def simplificar(a, meio, b, tol):
    """Douglas-Peucker sem recursão: tira os pontos do meio que desviam menos de [tol] metros da linha."""
    if len(meio) == 0:
        return meio
    pts = [a] + meio + [b]
    k = math.cos(math.radians(a[0])) * 111320.0
    xy = [((p[1] - a[1]) * k, (p[0] - a[0]) * 111320.0) for p in pts]
    manter = [False] * len(pts)
    manter[0] = manter[-1] = True
    pilha = [(0, len(pts) - 1)]
    while pilha:
        i, j = pilha.pop()
        (x1, y1), (x2, y2) = xy[i], xy[j]
        dx, dy = x2 - x1, y2 - y1
        L = math.hypot(dx, dy)
        maior, idx = 0.0, -1
        for m in range(i + 1, j):
            x, y = xy[m]
            d = abs(dy * (x - x1) - dx * (y - y1)) / L if L > 0 else math.hypot(x - x1, y - y1)
            if d > maior:
                maior, idx = d, m
        if idx >= 0 and maior > tol:
            manter[idx] = True
            pilha.append((i, idx)); pilha.append((idx, j))
    return [pts[m] for m in range(1, len(pts) - 1) if manter[m]]


def celulas_da_linha(pontos):
    """Células (0,01 grau) por onde a linha passa, com pontos a cada ~300 m nos trechos longos."""
    cs = set()
    for (la1, lo1), (la2, lo2) in zip(pontos, pontos[1:]):
        n = max(1, int(distancia(la1, lo1, la2, lo2) // 300))
        for s in range(n + 1):
            t = s / n
            cs.add(celula(la1 + (la2 - la1) * t, lo1 + (lo2 - lo1) * t))
    return cs


def distancia(lat1, lon1, lat2, lon2):
    """Metros entre dois pontos (plano local; ótimo para trechos curtos)."""
    k = math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot((lat2 - lat1) * 111320.0, (lon2 - lon1) * 111320.0 * k)


def celula(lat, lon):
    """Quadrado de 0,01 grau (~1 km) usado para buscar rápido no celular."""
    return int(math.floor((lat + 90) * 100)) * 100000 + int(math.floor((lon + 180) * 100))


# Locais úteis que quase sempre estão sem nome no mapa; o app dá um nome pelo tipo ("Campo de futebol").
# Bairros e localidades (com nome); cidade e estado não entram.
LUGARES = {"neighbourhood", "suburb", "quarter", "locality", "hamlet", "village", "isolated_dwelling", "farm", "square",
           "island", "islet"}
SEM_NOME_AMENITY = {"atm", "toilets", "drinking_water", "taxi", "bicycle_rental"}
SEM_NOME_LEISURE = {"pitch", "playground", "fitness_station", "sports_centre", "park", "track"}
PASSARELA = {"footway", "path", "steps", "cycleway", "pedestrian"}


# Vias que, sem nome, usam o código (ref) como nome.
RODOVIA_REF = {"motorway", "trunk", "primary", "secondary", "tertiary"}


def e_local(t):
    # Pontos de ônibus entram mesmo sem nome.
    if t.get("highway") == "bus_stop" or (t.get("public_transport") == "platform" and t.get("bus") == "yes"):
        return True
    if t.get("amenity") in SEM_NOME_AMENITY or t.get("leisure") in SEM_NOME_LEISURE:
        return True
    if not t.get("name"):
        return False
    if any(k in t for k in ("amenity", "shop", "tourism", "leisure", "healthcare")):
        return True
    # Grupos extras (30/12, para ter os lugares que o Soundscape mostra): empresas e escritórios, oficinas, emergência,
    # clubes, lugares históricos, natureza, bairros e localidades, construções (torre, farol) e prédios com nome.
    if any(k in t for k in ("office", "craft", "emergency", "club", "historic", "natural", "man_made")):
        return True
    if t.get("place") in LUGARES:
        return True
    if t.get("building", "no") != "no":
        return True
    return (t.get("office") == "government" or t.get("railway") in FERROVIA or t.get("aeroway") in AEROPORTO
            or t.get("public_transport") == "station")


def etiquetas(t):
    return ";".join(f"{k}={t[k].replace(';', ',')}" for k in CHAVES_LOCAL if k in t)


# Redutores de velocidade (traffic_calming): lombadas, quebra-molas e parecidos.
LOMBADAS = {
    "bump": "lombada", "hump": "lombada", "yes": "lombada", "cushion": "lombada", "mini_bumps": "lombada",
    "table": "lombada elevada", "rumble_strip": "sonorizador", "chicane": "chicane",
    "choker": "estreitamento da pista", "dip": "valeta",
}


def e_faixa(t):
    """Nó que vai para a tabela faixas: travessias, semáforos, lombadas e passagens de nível."""
    return (t.get("highway") in ("crossing", "traffic_signals") or "traffic_calming" in t
            or t.get("railway") in ("level_crossing", "crossing"))


def tipo_faixa(t):
    # Mesmo critério do app (geofilho/gpsg, osm/Osm.kt, pedestrianKind).
    hw = t.get("highway")
    tc = t.get("traffic_calming")
    rw = t.get("railway")
    if rw == "level_crossing":
        return "passagem de nível"
    if rw == "crossing":
        return "travessia de trilho"
    if hw == "traffic_signals":
        return "semáforo"
    if hw == "crossing":
        c = t.get("crossing", "")
        if c == "unmarked" or c == "no":
            return LOMBADAS.get(tc) if tc else None
        if tc == "table":
            return "faixa de pedestre elevada"
        if c == "traffic_signals" or t.get("crossing:signals") == "yes":
            return "faixa de pedestre com semáforo"
        return "faixa de pedestre"
    if tc:
        return LOMBADAS.get(tc)
    return None


def detalhes_faixa(t):
    """Detalhes da travessia importantes para quem é cego, separados por "|": tatil, ilha, guia rebaixada, guia alta."""
    d = []
    if t.get("tactile_paving") in ("yes", "contrasted", "primitive", "incorrect"):
        d.append("tatil")
    if t.get("crossing:island") == "yes" or t.get("crossing") == "island":
        d.append("ilha")
    k = t.get("kerb")
    if k in ("lowered", "flush", "no"):
        d.append("guia rebaixada")
    elif k in ("raised", "yes"):
        d.append("guia alta")
    return "|".join(d)


# Barreiras numa via a pé (nó): o que falar.
OBSTACULOS = {
    "bollard": "pilarete", "block": "bloco de concreto", "chain": "corrente", "rope": "corda",
    "gate": "portão", "swing_gate": "portão", "kissing_gate": "portão", "wicket_gate": "portão",
    "lift_gate": "cancela", "turnstile": "catraca", "full-height_turnstile": "catraca",
    "cycle_barrier": "barreira de bicicleta", "stile": "passagem estreita", "bump_gate": "portão",
    "jersey_barrier": "barreira de concreto", "planter": "vaso de plantas", "log": "tronco",
}


def tipo_obstaculo(t):
    b = t.get("barrier")
    if b == "kerb":
        k = t.get("kerb")
        if k in ("lowered", "flush", "no"):
            return "guia rebaixada"
        if k in ("raised", "yes", None):
            return "degrau"
        return None
    return OBSTACULOS.get(b)


def calcada(t):
    """Calçada da rua (no sentido em que a via foi desenhada): -1 não se sabe, 0 sem calçada, 1 só à esquerda,
    2 só à direita, 3 dos dois lados (também quando está desenhada à parte)."""
    tem = lambda v: v in ("yes", "separate", "both")
    s = t.get("sidewalk")
    esq, dir_ = t.get("sidewalk:left"), t.get("sidewalk:right")
    b = t.get("sidewalk:both")
    if b is not None:
        return 3 if tem(b) else 0 if b == "no" else -1
    if s in ("both", "separate", "yes"):
        return 3
    if s in ("no", "none"):
        return 0
    if s == "left":
        return 1
    if s == "right":
        return 2
    if esq is not None or dir_ is not None:
        e, d = tem(esq), tem(dir_)
        if e and d:
            return 3
        if e and dir_ == "no":
            return 1
        if d and esq == "no":
            return 2
        if esq == "no" and dir_ == "no":
            return 0
    return -1


def slug(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return "".join(c if c.isalnum() else "-" for c in s).strip("-")


class Coletor(osmium.SimpleHandler):
    def __init__(self, esquinas=frozenset()):
        super().__init__()
        self.esquinas = esquinas  # nós da malha (cruzamentos entre vias a pé e pontas)
        self.arestas = []     # (a, b, metros, índice do nome ou -1, tipo, pontos do meio em bytes, lat do meio, lon do meio)
        self.nos = {}         # nó da malha -> (lat, lon)
        self.wkb = osmium.geom.WKBFactory()
        self.locais = []      # (id, nome, etiquetas, lat, lon)
        self.contornos = {}   # id do local -> pontos da beirada em bytes (int32 lat, lon * 1e6)
        self.faixas = []      # (id, tipo, lat, lon, detalhes)
        self.barreiras = {}   # nó com barreira -> (tipo, lat, lon); só vira obstáculo se estiver numa via a pé
        self.obstaculos = []  # (id, tipo, lat, lon)
        self.enderecos = []   # (rua, número, lat, lon)
        self.predios = []     # (pontos da beirada em bytes, lat, lon) dos prédios grandes que não são locais
        self.nomes = []       # nome de exibição
        self.indice_nome = {}  # nome em minúsculas -> índice
        self.rua_do_no = {}   # nó -> índice do primeiro nome de rua que passa nele
        self.cruzamentos = {}  # nó -> [conjunto de índices de nomes, lat, lon]
        self.estados = {}     # UF -> geometria
        self.cidades = []     # (nome, ibge, geometria)

    def node(self, n):
        t = n.tags
        if "addr:housenumber" in t and "addr:street" in t and n.location.valid():
            self.enderecos.append((t["addr:street"], t["addr:housenumber"], n.location.lat, n.location.lon))
        if e_faixa(t):
            tipo = tipo_faixa(t)
            if tipo:
                self.faixas.append((n.id, tipo, n.location.lat, n.location.lon, detalhes_faixa(t)))
            return
        if "barrier" in t:
            ob = tipo_obstaculo(t)
            if ob and n.location.valid():
                self.barreiras[n.id] = (ob, n.location.lat, n.location.lon)
        if e_local(t):
            self.locais.append((f"n{n.id}", t.get("name", ""), etiquetas(t), n.location.lat, n.location.lon))

    def way(self, w):
        t = w.tags
        nome = t.get("name")
        # Rodovia sem nome no mapa (ex.: a BR-153 dentro de Araguaína): o código dela (ref) vira o nome, para o app poder
        # dizer "Atravesse a BR-153" em vez de uma curva sem rua.
        if not nome and t.get("highway") in RODOVIA_REF and t.get("ref"):
            nome = t["ref"].split(";")[0].strip()
        # Passarela: calçada ou caminho que é ponte. Vira um local no meio do trecho.
        if t.get("highway") in PASSARELA and t.get("bridge") not in (None, "no"):
            pontos = [nd.location for nd in w.nodes if nd.location.valid()]
            if pontos:
                meio = pontos[len(pontos) // 2]
                self.locais.append((f"w{w.id}", nome or "", f"highway={t['highway']};bridge=yes", meio.lat, meio.lon))
        if e_via_pe(t):
            self.malha(w, t, nome)
            # Barreiras nos nós desta via a pé viram obstáculos (uma vez só).
            if self.barreiras:
                for nd in w.nodes:
                    b = self.barreiras.pop(nd.ref, None)
                    if b:
                        self.obstaculos.append((nd.ref, b[0], b[1], b[2]))
        elif t.get("highway") in RUAS and nome:
            self.malha(w, t, nome, tipo=6)
        if t.get("highway") not in RUAS or not nome:
            return
        chave = nome.strip().lower()
        idx = self.indice_nome.get(chave)
        if idx is None:
            idx = len(self.nomes)
            self.nomes.append(nome.strip())
            self.indice_nome[chave] = idx
        anterior = None
        for nd in w.nodes:
            if not nd.location.valid():
                anterior = None
                continue
            lat, lon = nd.location.lat, nd.location.lon
            anterior = (lat, lon)
            velho = self.rua_do_no.get(nd.ref)
            if velho is None:
                self.rua_do_no[nd.ref] = idx
            elif velho != idx:
                c = self.cruzamentos.get(nd.ref)
                if c is None:
                    self.cruzamentos[nd.ref] = [{velho, idx}, lat, lon]
                else:
                    c[0].add(idx)

    def indice(self, nome):
        chave = nome.strip().lower()
        idx = self.indice_nome.get(chave)
        if idx is None:
            idx = len(self.nomes)
            self.nomes.append(nome.strip())
            self.indice_nome[chave] = idx
        return idx

    def malha(self, w, t, nome, tipo=None):
        """Corta a via nas esquinas: cada pedaço entre dois nós da malha vira uma aresta."""
        idx = self.indice(nome) if nome else -1
        tipo = tipo_via(t) if tipo is None else tipo
        cal = calcada(t) if tipo in (0, 5) else -1
        inicio = None   # (ref, lat, lon)
        meio = []       # pontos entre as esquinas
        metros = 0.0
        ant = None
        nos = list(w.nodes)
        for i, nd in enumerate(nos):
            if not nd.location.valid():
                inicio = None; meio = []; metros = 0.0; ant = None
                continue
            lat, lon = nd.location.lat, nd.location.lon
            if ant is not None:
                metros += distancia(ant[0], ant[1], lat, lon)
            ant = (lat, lon)
            esquina = nd.ref in self.esquinas or i == 0 or i == len(nos) - 1
            if inicio is None:
                inicio = (nd.ref, lat, lon); meio = []; metros = 0.0
                continue
            if esquina:
                pts = array.array("i")
                for la, lo in simplificar((inicio[1], inicio[2]), meio, (lat, lon), 1.0):
                    pts.append(int(round(la * 1e6))); pts.append(int(round(lo * 1e6)))
                self.nos[inicio[0]] = (inicio[1], inicio[2])
                self.nos[nd.ref] = (lat, lon)
                self.arestas.append((inicio[0], nd.ref, round(metros, 1), idx, tipo, pts.tobytes(),
                                     (inicio[1] + lat) / 2, (inicio[2] + lon) / 2, cal))
                inicio = (nd.ref, lat, lon); meio = []; metros = 0.0
            else:
                meio.append((lat, lon))

    def area(self, a):
        t = a.tags
        if t.get("boundary") == "administrative" and t.get("admin_level") in ("4", "8"):
            try:
                g = shapely.make_valid(shapely.wkb.loads(self.wkb.create_multipolygon(a), hex=True))
            except Exception:
                return
            if t.get("admin_level") == "4":
                iso = t.get("ISO3166-2", "")
                if iso.startswith("BR-"):
                    self.estados[iso[3:]] = g
            elif t.get("name"):
                ibge = t.get("IBGE:GEOCODIGO") or t.get("ref:IBGE") or ""
                self.cidades.append((t.get("name").strip(), ibge, g))
            return
        com_numero = "addr:housenumber" in t and "addr:street" in t
        predio = t.get("building", "no") != "no"
        if (com_numero or predio) and not e_local(t):
            try:
                g = shapely.wkb.loads(self.wkb.create_multipolygon(a), hex=True)
                p = g.representative_point()
            except Exception:
                return
            if com_numero:
                self.enderecos.append((t["addr:street"], t["addr:housenumber"], p.y, p.x))
            # Prédio grande (mesmo sem nome): o app junta as lojas que ficam dentro dele.
            if predio and g.area * 111320.0 * 111320.0 * math.cos(math.radians(p.y)) >= PREDIO_MIN_M2:
                c = contorno(g)
                if c is not None:
                    self.predios.append((c, p.y, p.x))
            return
        if e_local(t):
            try:
                g = shapely.wkb.loads(self.wkb.create_multipolygon(a), hex=True)
                p = g.representative_point()
            except Exception:
                return
            if com_numero:
                self.enderecos.append((t["addr:street"], t["addr:housenumber"], p.y, p.x))
            origem = "w" if a.from_way() else "r"
            ident = f"{origem}{a.orig_id()}"
            self.locais.append((ident, t.get("name", ""), etiquetas(t), p.y, p.x))
            # Bairro e localidade ficam só como ponto: a beirada de um bairro inteiro deixaria tudo "dentro" dele.
            if t.get("place") in LUGARES and t.get("place") != "square":
                return
            c = contorno(g)
            if c is not None:
                self.contornos[ident] = c


def contorno(g):
    """Beirada do maior pedaço da área, simplificada (int32 lat, lon * 1e6); None para lugares pequenos."""
    try:
        if g.geom_type == "MultiPolygon":
            g = max(g.geoms, key=lambda x: x.area)
        if g.geom_type != "Polygon" or g.is_empty:
            return None
        x0, y0, x1, y1 = g.bounds
        if distancia(y0, x0, y1, x1) < CONTORNO_MIN_M:
            return None
        anel = shapely.Polygon(g.exterior)
        tol = CONTORNO_TOL_M / 111320.0
        while True:
            s = shapely.simplify(anel, tol, preserve_topology=True)
            pts = list(s.exterior.coords)[:-1] if s.geom_type == "Polygon" and not s.is_empty else []
            if len(pts) <= CONTORNO_MAX_PONTOS or tol > 0.01:
                break
            tol *= 2
        if len(pts) < 3:
            return None
        arr = array.array("i")
        for lon, lat in pts:
            arr.append(int(round(lat * 1e6))); arr.append(int(round(lon * 1e6)))
        return arr.tobytes()
    except Exception:
        return None


def escrever_db(caminho, nome, locais, nomes, cruz, faixas, arestas=(), nos=None, obstaculos=(), contornos=None, enderecos=(), predios=()):
    if os.path.exists(caminho):
        os.remove(caminho)
    db = sqlite3.connect(caminho)
    db.executescript("""
        CREATE TABLE info(chave TEXT PRIMARY KEY, valor TEXT);
        CREATE TABLE locais(id TEXT, nome TEXT, etiquetas TEXT, lat REAL, lon REAL, celula INTEGER);
        CREATE TABLE contornos(id TEXT PRIMARY KEY, pontos BLOB);
        CREATE TABLE predios(pontos BLOB, celula INTEGER);
        CREATE TABLE enderecos(rua TEXT, numero TEXT, lat REAL, lon REAL, celula INTEGER);
        CREATE TABLE cruzamentos(id INTEGER, ruas TEXT, lat REAL, lon REAL, celula INTEGER);
        CREATE TABLE faixas(id INTEGER, tipo TEXT, lat REAL, lon REAL, celula INTEGER, detalhes TEXT);
        CREATE TABLE obstaculos(id INTEGER, tipo TEXT, lat REAL, lon REAL, celula INTEGER);
        CREATE TABLE nos(id INTEGER PRIMARY KEY, lat REAL, lon REAL);
        CREATE TABLE ruas(id INTEGER PRIMARY KEY, nome TEXT);
        CREATE TABLE arestas(a INTEGER, b INTEGER, metros REAL, rua INTEGER, tipo INTEGER, pontos BLOB, celula INTEGER, calcada INTEGER);
    """)
    db.executemany("INSERT INTO info VALUES(?,?)", [
        ("versao", str(VERSAO_FORMATO)), ("nome", nome),
        ("fonte", "© colaboradores do OpenStreetMap (ODbL)"),
    ])
    db.executemany("INSERT INTO locais VALUES(?,?,?,?,?,?)", ((i, n, e, la, lo, celula(la, lo)) for i, n, e, la, lo in locais))
    if contornos:
        db.executemany("INSERT INTO contornos VALUES(?,?)", ((x[0], contornos[x[0]]) for x in locais if x[0] in contornos))
    db.executemany("INSERT INTO cruzamentos VALUES(?,?,?,?,?)",
                   ((i, "|".join(sorted(nomes[x] for x in s)), la, lo, celula(la, lo)) for i, s, la, lo in cruz))
    db.executemany("INSERT INTO faixas VALUES(?,?,?,?,?,?)", ((i, t, la, lo, celula(la, lo), d) for i, t, la, lo, d in faixas))
    db.executemany("INSERT INTO obstaculos VALUES(?,?,?,?,?)", ((i, t, la, lo, celula(la, lo)) for i, t, la, lo in obstaculos))
    db.executemany("INSERT INTO predios VALUES(?,?)", ((c, celula(la, lo)) for c, la, lo in predios))
    db.executemany("INSERT INTO enderecos VALUES(?,?,?,?,?)", ((r, n, la, lo, celula(la, lo)) for r, n, la, lo in enderecos))
    if arestas:
        usados_nos = set()
        usadas_ruas = set()
        for a, b, _, r, _, _, _, _, _ in arestas:
            usados_nos.add(a); usados_nos.add(b)
            if r >= 0:
                usadas_ruas.add(r)
        db.executemany("INSERT INTO nos VALUES(?,?,?)", ((n, nos[n][0], nos[n][1]) for n in usados_nos))
        db.executemany("INSERT INTO ruas VALUES(?,?)", ((r, nomes[r]) for r in usadas_ruas))
        def linhas():
            # Uma linha por célula que a aresta cruza: assim a busca por células acha também as arestas longas.
            for a, b, m, r, t, p, la, lo, cal in arestas:
                meio = array.array("i"); meio.frombytes(p)
                pontos = [nos[a]] + [(meio[i] / 1e6, meio[i + 1] / 1e6) for i in range(0, len(meio), 2)] + [nos[b]]
                for cel in celulas_da_linha(pontos):
                    yield (a, b, m, r, t, p, cel, cal)
        db.executemany("INSERT INTO arestas VALUES(?,?,?,?,?,?,?,?)", linhas())
    db.executescript("""
        CREATE INDEX locais_celula ON locais(celula);
        CREATE INDEX cruzamentos_celula ON cruzamentos(celula);
        CREATE INDEX faixas_celula ON faixas(celula);
        CREATE INDEX obstaculos_celula ON obstaculos(celula);
        CREATE INDEX enderecos_celula ON enderecos(celula);
        CREATE INDEX predios_celula ON predios(celula);
        CREATE INDEX arestas_celula ON arestas(celula);
    """)
    db.commit()
    db.execute("VACUUM")
    db.close()


def comprimido(caminho):
    with open(caminho, "rb") as f:
        return gzip.compress(f.read(), compresslevel=9)


def dentro(geom, lats, lons):
    """Máscara dos pontos dentro da geometria (com corte rápido pelo retângulo antes)."""
    if len(lats) == 0:
        return np.zeros(0, dtype=bool)
    x0, y0, x1, y1 = geom.bounds
    caixa = (lons >= x0) & (lons <= x1) & (lats >= y0) & (lats <= y1)
    m = np.zeros(len(lats), dtype=bool)
    idx = np.nonzero(caixa)[0]
    if len(idx):
        shapely.prepare(geom)
        m[idx] = shapely.contains_xy(geom, lons[idx], lats[idx])
    return m


def main():
    origem, regiao, saida = sys.argv[1], sys.argv[2], sys.argv[3]
    sufixo = f"-{sys.argv[4]}" if len(sys.argv) > 4 and sys.argv[4] else ""
    os.makedirs(saida, exist_ok=True)
    # Primeira leitura: esquinas da malha a pé (nós usados por mais de uma via, e as pontas).
    conta = ContaNos()
    conta.apply_file(origem)
    refs = np.frombuffer(conta.refs, dtype=np.int64)
    valores, vezes = np.unique(refs, return_counts=True)
    esquinas = frozenset(valores[vezes >= 2].tolist())
    del conta, refs, valores, vezes
    print(f"{len(esquinas)} esquinas na malha a pé", flush=True)
    c = Coletor(esquinas)
    # locations=True guarda a posição dos nós para montar ruas e áreas.
    c.apply_file(origem, locations=True, idx="flex_mem")
    c.esquinas = frozenset()
    print(f"{len(c.locais)} locais, {len(c.cruzamentos)} cruzamentos, "
          f"{len(c.faixas)} faixas, {len(c.obstaculos)} obstáculos, {len(c.enderecos)} endereços, {len(c.predios)} prédios grandes, {len(c.arestas)} arestas, {len(c.estados)} estados, {len(c.cidades)} cidades", flush=True)

    loc_lat = np.array([x[3] for x in c.locais]); loc_lon = np.array([x[4] for x in c.locais])
    cruz = [(k, v[0], v[1], v[2]) for k, v in c.cruzamentos.items()]
    cz_lat = np.array([x[2] for x in cruz]); cz_lon = np.array([x[3] for x in cruz])
    fx_lat = np.array([x[2] for x in c.faixas]); fx_lon = np.array([x[3] for x in c.faixas])
    ar_lat = np.array([x[6] for x in c.arestas]); ar_lon = np.array([x[7] for x in c.arestas])
    ob_lat = np.array([x[2] for x in c.obstaculos]); ob_lon = np.array([x[3] for x in c.obstaculos])
    en_lat = np.array([x[2] for x in c.enderecos]); en_lon = np.array([x[3] for x in c.enderecos])
    pr_lat = np.array([x[1] for x in c.predios]); pr_lon = np.array([x[2] for x in c.predios])

    def recorte(geom):
        ml, mc, mf = dentro(geom, loc_lat, loc_lon), dentro(geom, cz_lat, cz_lon), dentro(geom, fx_lat, fx_lon)
        ma, mo, me = dentro(geom, ar_lat, ar_lon), dentro(geom, ob_lat, ob_lon), dentro(geom, en_lat, en_lon)
        mp = dentro(geom, pr_lat, pr_lon)
        return ([c.locais[i] for i in np.nonzero(ml)[0]],
                [cruz[i] for i in np.nonzero(mc)[0]], [c.faixas[i] for i in np.nonzero(mf)[0]],
                [c.arestas[i] for i in np.nonzero(ma)[0]], [c.obstaculos[i] for i in np.nonzero(mo)[0]],
                [c.enderecos[i] for i in np.nonzero(me)[0]], [c.predios[i] for i in np.nonzero(mp)[0]])

    # Cidades de cada estado: pelo código IBGE; sem código, pelo estado que contém a cidade.
    cidades_uf = {uf: [] for uf in REGIOES[regiao]}
    for nome, ibge, g in c.cidades:
        uf = UF_IBGE.get(ibge[:2]) if ibge else None
        if uf is None:
            p = g.representative_point()
            uf = next((u for u, eg in c.estados.items() if eg.contains(p)), None)
        if uf in cidades_uf:
            cidades_uf[uf].append((nome, ibge, g))

    indice = {"regiao": NOME_REGIAO[regiao], "estados": []}
    tmp = tempfile.mkdtemp()
    for uf in REGIOES[regiao]:
        geom = c.estados.get(uf)
        if geom is None:
            # Sem a divisa do estado no mapa: usa a união das cidades.
            gs = [g for _, _, g in cidades_uf[uf]]
            if not gs:
                print(f"AVISO: {uf} sem divisa e sem cidades, ignorado", flush=True)
                continue
            geom = shapely.union_all(gs)
        geom = shapely.buffer(geom, MARGEM_CIDADE)
        locais, cz, fx, ar, ob, en, pr = recorte(geom)
        db = os.path.join(tmp, f"estado-{uf.lower()}.db")
        escrever_db(db, NOME_UF[uf], locais, c.nomes, cz, fx, ar, c.nos, ob, c.contornos, en, pr)
        gz = comprimido(db)
        arq_estado = f"estado-{uf.lower()}{sufixo}.db.gz"
        arq_cidades = f"cidades-{uf.lower()}{sufixo}.bin"
        with open(os.path.join(saida, arq_estado), "wb") as f:
            f.write(gz)
        x0, y0, x1, y1 = geom.bounds
        estado = {
            "uf": uf, "nome": NOME_UF[uf], "regiao": NOME_REGIAO[regiao],
            "arquivo": arq_estado, "tamanho": len(gz),
            "caixa": [round(y0, 5), round(x0, 5), round(y1, 5), round(x1, 5)],
            "locais": len(locais), "cidades": [],
        }
        print(f"{uf}: {len(locais)} locais, {len(en)} endereços, {len(pr)} prédios grandes, {len(ar)} arestas, {len(gz) // 1024} KB", flush=True)

        # Cidades, uma atrás da outra num arquivo só.
        inicio = 0
        with open(os.path.join(saida, arq_cidades), "wb") as bin_:
            for nome, ibge, g in sorted(cidades_uf[uf], key=lambda x: slug(x[0])):
                gb = shapely.buffer(g, MARGEM_CIDADE)
                l2, c2, f2, a2, o2, e2, p2 = recorte(gb)
                db2 = os.path.join(tmp, "cidade.db")
                escrever_db(db2, nome, l2, c.nomes, c2, f2, a2, c.nos, o2, c.contornos, e2, p2)
                dados = comprimido(db2)
                bin_.write(dados)
                cx0, cy0, cx1, cy1 = gb.bounds
                estado["cidades"].append({
                    "nome": nome, "ibge": ibge, "inicio": inicio, "tamanho": len(dados),
                    "caixa": [round(cy0, 5), round(cx0, 5), round(cy1, 5), round(cx1, 5)],
                })
                inicio += len(dados)
        estado["arquivo_cidades"] = arq_cidades
        estado["tamanho_cidades"] = inicio
        print(f"{uf}: {len(estado['cidades'])} cidades, {inicio // 1024} KB", flush=True)
        indice["estados"].append(estado)

    with open(os.path.join(saida, f"regiao-{regiao}.json"), "w", encoding="utf-8") as f:
        json.dump(indice, f, ensure_ascii=False)


if __name__ == "__main__":
    main()
