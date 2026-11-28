# Pilot App Pro – map packs

Map data for the detailed offline map of the Pilot App Pro apps (pilotapppro.com). The files are attached to the
releases of this repository; the apps download them on a tap.

| File | Content |
|---|---|
| `world-vector-z7.pmtiles` | The whole world, zoom 0–7: land, water, land cover, main roads, railways, towns |
| `world-terrain-z6.pmtiles` | Terrain heights of the whole world, zoom 0–6 (about 1.2 km a pixel) |
| `scandinavia-vector-z12.pmtiles` | Norway, Sweden, Denmark and Finland, zoom 8–12: down to residential streets, runways and taxiways |
| `scandinavia-terrain-z9.pmtiles` | Terrain heights of the same area, zoom 7–9 (about 150 m a pixel) |

All four are [PMTiles](https://github.com/protomaps/PMTiles) version 3 archives.

## Sources and licences

- **Vector tiles:** © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors, made available under the
  [Open Database License](https://opendatacommons.org/licenses/odbl/1-0/) (ODbL 1.0). They are taken from the
  [Protomaps](https://protomaps.com) basemap daily build of 27 November 2026 and **changed**: only the layers
  `earth`, `water`, `landcover`, `landuse`, `roads` and `places` are kept, within them only the kinds of feature the
  apps draw, and of each feature only the properties `kind`, `kind_detail`, `name`, `name:en`, `population_rank`,
  `min_zoom` and `capital`. Geometry is unchanged. These changed tiles are offered under the same licence, ODbL 1.0.
- **Terrain tiles:** © [Mapterhorn](https://mapterhorn.com) and its data sources, see
  [mapterhorn.com/attribution](https://mapterhorn.com/attribution). Unchanged tiles (Terrarium encoding, WebP).

`build_map_pack.py` is the script that cut the files out of the two source archives (Python standard library only).

Not for navigation. The data can be wrong or out of date.
