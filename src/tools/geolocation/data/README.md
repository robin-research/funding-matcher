NUTS 2024 names mapping
=======================

`NUTS_AT_2024.csv` (bundled) maps every NUTS 2024 code to its name (all levels, all countries in
the classification). The geolocation tool loads it automatically to add region names to OpenCage
results.

CSV format:
- Header with at least the following columns (case-insensitive): `NUTS_ID`, `NUTS_NAME`
- Delimiter can be comma or semicolon (auto-detected)
- Example rows:

```
NUTS_ID,NUTS_NAME
DE,Deutschland
DE2,Bayern
DE21,Oberbayern
DE212,"München, Kreisfreie Stadt"
```

To update it, download the NUTS 2024 code list in a tabular format (CSV) from Eurostat/GISCO:
https://gisco-services.ec.europa.eu/distribution/v2/nuts/download/

Source and licence
------------------

The data comes from Eurostat/GISCO, © European Union. Eurostat permits reuse with acknowledgement of
the source.
