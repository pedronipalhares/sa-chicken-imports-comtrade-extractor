# Saudi Arabia · Chicken imports Comtrade

Compare Saudi poultry imports by origin. Separate changes in supplier mix from changes in overall import demand.

**Poultry and eggs** · Python 3.11 · [Portfolio index](https://github.com/pedronipalhares/equity-research-data)

> **Run timed out** · The offline suite passed. The live check reached its time limit before a complete result was verified. Allow additional time for the initial download.

## Data and method

**Source** — `comtradeapi.un.org`

1. [sa_chicken_imports_comtrade](extractors/sa_chicken_imports_comtrade.py) → `SA_IMPORTS_CHICKEN.csv`, `SA_IMPORTS_CHICKEN_SUMMARY.csv`.

**Implementation guide** — [`_load_partner_lookup()`](extractors/sa_chicken_imports_comtrade.py#L90) · [`_fetch_period()`](extractors/sa_chicken_imports_comtrade.py#L114) · [`_load_existing()`](extractors/sa_chicken_imports_comtrade.py#L167) · [`build_summary()`](extractors/sa_chicken_imports_comtrade.py#L225) · [`extract()`](extractors/sa_chicken_imports_comtrade.py#L244) · [`run()`](extractors/sa_chicken_imports_comtrade.py#L315)

## Installation

Use an isolated environment. The commands below use macOS or Linux.

```sh
git clone https://github.com/pedronipalhares/sa-chicken-imports-comtrade-extractor.git
cd sa-chicken-imports-comtrade-extractor
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Access and configuration

The code does not require an API key. Access remains subject to the source provider’s terms and availability.

For a shorter first download set `COMTRADE_START=2026-09` in the environment. The default start is 2015-01. Use a fresh output folder when comparing different backfill windows. Monthly requests are subject to Comtrade quotas.

## Run and verify

```sh
python -m unittest -v
python run.py --check
python run.py
```

The tests load the source modules with outbound connections disabled and check local file writes, empty results, path containment and log redaction. The second command prints the [execution plan](source.json) without downloading data. The final command runs the pipeline.

## Outputs

Look under `datasets/`. The runner checks for populated files and reports how many were written during this run. A prior file can remain available when the source has no update. Check observation dates before using it.

| File or pattern | Fields and units |
| --- | --- |
| `SA_IMPORTS_CHICKEN.csv` | `Year`, `Month`, `Date`, `Period`, `HS_Code`, `Product`, `Partner`, `Partner_ISO3`, `Partner_Code`, `KG_LIQUIDO`, `CIF_Value_USD`, `Price_USD_per_ton` |
| `SA_IMPORTS_CHICKEN_SUMMARY.csv` | `Date`, `Period`, `Partner`, `Partner_ISO3`, `Volume_tons`, `CIF_Value_USD`, `N_Products`, `Price_USD_per_ton` |

## Inspect a result

Run this from the repository root after a successful refresh.

```python
from pathlib import Path

import pandas as pd

files = sorted(Path("datasets").glob("SA_IMPORTS_CHICKEN.csv"))
if not files:
    raise FileNotFoundError("Check the download summary and available products.")
frame = pd.read_csv(files[0], low_memory=False)
print(files[0].name, frame.shape)
print(frame.columns.tolist())
print(frame.tail(5).to_string(index=False))
```

## Troubleshooting and reproducibility

- **Access error** — Check the provider’s availability and your access rights. For HTTP 429, wait before retrying. Keep certificate verification enabled.
- **Empty or changed output** — Compare the source release with the expected fields above. Review the parser before filling gaps or treating missing values as zero.
- **Revision history** — Archive dated copies outside Git and record the retrieval date and source release. Re-running the same query can revise prior periods.

The repository tracks code and declared reference files. Credentials, local inputs, downloaded data, logs and virtual environments stay out of Git. Review the original provider’s terms before sharing derived data.
