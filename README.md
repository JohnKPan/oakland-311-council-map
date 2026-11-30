# Illegal dumping by Oakland Council District

**Live map: https://johnkpan.github.io/oakland-311-council-map/**

The page maps every Oakland 311 illegal-dumping ticket (Aug 2013 onward) to the seven City
Council districts as a hex heat map, for any time frame you choose.

- **Fixed-size hexes.** The grid is laid out in metres (50 m, 100 m, 250 m, 500 m or 1 km side to side; 100 m by default),
  so a cell covers the same ground at every zoom level. Zooming in makes the hexes bigger on
  screen; it never re-bins them.
- **Time frame.** Use the presets, the date boxes, or drag across the monthly bar chart.
- **Districts.** Each ticket is assigned to a district by point-in-polygon against the current
  (2022) boundaries. The table gives reports, share, reports per square mile of *land* (bay water
  is subtracted), and the monthly average.
- **District filter.** Tick districts in the table to show them on the map (District 6 only by
  default). The table always lists every district so you can compare.
- **Colors.** Scale: linear (default), square root, log or quantile. Range: 10 to 50 reports by default
  for 100 m hexes (other sizes start on Auto); Auto uses the 10th to 90th percentile hex; or set
  your own min/max, which stays put as you change the time frame.
  Palettes: Viridis (default), Blue, Heat, Magma. Opacity slider (40% default).
- **Report types.** All illegal-dumping types are on by default. Abandoned vehicles, homeless
  encampments, overflowing and broken litter cans and green bag pick-ups are included but start unticked (edit `TYPES` / `OTHER_DESCRIPTIONS` in the build script
  to change the list).
- **Advanced mode.** By default the sidebar shows only the time frame, the district table and the
  color legend. The "Advanced mode" checkbox reveals hex size, colors, report types and the data
  notes; each browser remembers the choice.
- **Shareable links.** The URL hash holds every setting above.

## Weekly refresh

A GitHub Action (`.github/workflows/refresh.yml`) rebuilds the page from fresh 311 data every
Monday at 15:00 UTC and deploys it to GitHub Pages. It also runs on every push to `main`, and you
can run it by hand from the Actions tab ("Build and deploy map" → "Run workflow"). The generated
`index.html` is not committed; it only lives in the Pages deployment.

## Rebuilding locally

```
pip install -r requirements.txt
python build_council_map.py --refresh
```

This needs `numpy`, `shapely` and `requests`. It downloads the tickets (about 370k rows, cached
in `.cache/` for 12 hours), the district polygons and Census water polygons (saved in `data/` as a
fallback), then writes `index.html` from `template.html`. Edit `template.html`, not `index.html`.

## Sources

- [Oakland 311 service requests](https://data.oaklandca.gov/Infrastructure/Service-requests-received-by-the-Oakland-Call-Cent/quth-gb8e): rows whose description contains "Illegal Dumping"
- [City of Oakland council districts](https://oakland-oakgis.opendata.arcgis.com/datasets/city-of-oakland-council-districts) (OakGIS, `CouncilDistrict_2022_Revised` layer: same geometry, current councilmembers)
- Water areas: US Census TIGERweb Areal Hydrography
- Basemap: Esri World Street Map (© Esri, HERE, Garmin, USGS, OpenStreetMap contributors)
