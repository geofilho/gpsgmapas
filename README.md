# Mapas do GPSG

Mapas para usar sem internet no app GPSG (GPS falado para pessoas cegas e com baixa visão).

Todo mês o GitHub Actions baixa as regiões do Brasil do [Geofabrik](https://download.geofabrik.de/south-america/brazil.html),
separa o que o GPSG usa (ruas, cruzamentos, pontos de interesse, faixas de pedestre com piso tátil, ilha e guia, semáforos, pontos de ônibus, obstáculos nas calçadas, como frades e portões, de que lado cada rua tem calçada o contorno dos lugares grandes, como igrejas e shoppings, o endereço dos lugares e os números das casas e prédios, quando o mapa tem)
e publica um arquivo por estado e as cidades de cada estado, nas Releases deste repositório.

- `gerar.py` gera os mapas de uma região.
- `juntar.py` monta o índice (`indice.json`) com todos os estados e cidades.
- `.github/workflows/gerar-mapas.yml` roda tudo uma vez por mês, ou à mão em Actions.

## Dados

Os mapas são dados do OpenStreetMap: © colaboradores do OpenStreetMap, disponíveis sob a
[Open Database License (ODbL)](https://opendatacommons.org/licenses/odbl/).

## Autoria

Os scripts deste repositório são de autoria de **geofilho** ([github.com/geofilho](https://github.com/geofilho)), todos os direitos reservados.
Para pedir autorização de uso, [abra uma issue](https://github.com/geofilho/gpsgmapas/issues).
