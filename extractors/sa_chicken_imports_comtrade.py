"""
Saudi Arabia monthly chicken imports by partner country and HS-6 product,
sourced from the UN Comtrade public preview API.

Source: https://comtradeapi.un.org/public/v1/preview/C/M/HS
Reporter: Saudi Arabia (M49 code 682). Frequency: monthly.
Units: net weight in kg, values in USD (CIF — the only value Saudi reports
on the import side; fobvalue comes back null).

Covers the whole chicken complex (Gallus domesticus): whole birds and cuts,
fresh/chilled and frozen, plus prepared/preserved chicken. Saudi monthly
reporting to Comtrade begins in January 2015; earlier probes return empty.

All five HS codes fit in a single API call per month (~10-15 partner rows per
code, far below the 500-record cap).

Saves to: SA_IMPORTS_CHICKEN.csv          (partner x product breakdown)
          SA_IMPORTS_CHICKEN_SUMMARY.csv (monthly totals per partner country)
"""

import logging
import os
import sys
import time
from datetime import date
from pathlib import Path

import pandas as pd
import requests
import urllib3

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from import_utils import ensure_datasets_dir, save_dataset

# Offline compatibility (tolerant import).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from offline_io import track_run, record_series  # noqa: E402
OFFLINE_ENABLED = True

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


CHICKEN_PRODUCTS = {
    '020711': 'Whole chicken, fresh/chilled',
    '020712': 'Whole chicken, frozen',
    '020713': 'Chicken cuts & offal, fresh/chilled',
    '020714': 'Chicken cuts & offal, frozen',
    '160232': 'Prepared/preserved chicken',
}

DATASET_NAME = 'SA_IMPORTS_CHICKEN'
BREAKDOWN_FILE = f'{DATASET_NAME}.csv'
SUMMARY_FILE = f'{DATASET_NAME}_SUMMARY.csv'


class SaudiChickenImportsExtractor:
    API_URL = 'https://comtradeapi.un.org/public/v1/preview/C/M/HS'
    PARTNER_REF_URL = 'https://comtradeapi.un.org/files/v1/app/reference/partnerAreas.json'
    REPORTER_CODE = 682  # Saudi Arabia (M49)
    # Saudi monthly Comtrade data starts in January 2015; 2014 and earlier are
    # empty across every chicken code (probed through 2013).
    START_PERIOD = os.getenv("COMTRADE_START", "201501").replace("-", "")
    REQUEST_SLEEP = 2.0  # seconds between calls; preview throttles to ~1 req/s
    MAX_RETRIES = 8
    MAX_BACKOFF = 60

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 '
                          '(KHTML, like Gecko) Version/17.4 Safari/605.1.15',
            'Accept': 'application/json',
        })
        self._partner_lookup: dict[int, dict] | None = None
        self._last_call_at = 0.0
        # Periods that exhausted every retry — surfaced at the end so a partial
        # backfill is never mistaken for a complete one.
        self.failed_periods: list[str] = []

    def _throttle(self):
        """Hold the ~1 req/s preview limit."""
        elapsed = time.monotonic() - self._last_call_at
        if elapsed < self.REQUEST_SLEEP:
            time.sleep(self.REQUEST_SLEEP - elapsed)
        self._last_call_at = time.monotonic()

    def _load_partner_lookup(self) -> dict[int, dict]:
        if self._partner_lookup is not None:
            return self._partner_lookup
        logger.info('Loading Comtrade partner reference list...')
        r = self.session.get(self.PARTNER_REF_URL, timeout=30, verify=True)
        r.raise_for_status()
        results = r.json().get('results', [])
        self._partner_lookup = {
            int(row['id']): {
                'desc': row.get('PartnerDesc') or row.get('text'),
                'iso3': row.get('PartnerCodeIsoAlpha3'),
            }
            for row in results
            if row.get('id') is not None
        }
        logger.info(f'Loaded {len(self._partner_lookup)} partner codes')
        return self._partner_lookup

    @staticmethod
    def _month_range(start: str, end: str) -> list[str]:
        start_dt = pd.to_datetime(start + '01', format='%Y%m%d')
        end_dt = pd.to_datetime(end + '01', format='%Y%m%d')
        return [d.strftime('%Y%m') for d in pd.date_range(start_dt, end_dt, freq='MS')]

    def _fetch_period(self, period: str) -> tuple[list[dict], bool]:
        """Return (rows, ok). ok is False when the call exhausted its retries,
        so a failed call is never mistaken for a genuinely empty month."""
        params = {
            'reporterCode': self.REPORTER_CODE,
            'period': period,
            'cmdCode': ','.join(CHICKEN_PRODUCTS),
            'flowCode': 'M',
            'maxRecords': 500,
        }
        for attempt in range(1, self.MAX_RETRIES + 1):
            backoff = min(2 ** attempt, self.MAX_BACKOFF)
            try:
                self._throttle()
                r = self.session.get(self.API_URL, params=params, timeout=90, verify=True)
                if r.status_code == 429:
                    # The endpoint returns the cooldown it wants; prefer it over
                    # our own guess, but never sleep less than the backoff.
                    try:
                        wait = max(float(r.headers.get('Retry-After', 0)), backoff)
                    except (TypeError, ValueError):
                        wait = backoff
                    logger.warning(f'{period}: 429 (attempt {attempt}), sleeping {wait:.0f}s')
                    time.sleep(wait)
                    continue
                r.raise_for_status()
                data = r.json()
                rows = data.get('data') or []
                count = data.get('count', len(rows))
                if count >= 500:
                    logger.warning(f'{period}: hit 500-row cap — data may be truncated')
                return rows, True
            except requests.RequestException as exc:
                logger.warning(f'{period} attempt {attempt}: {exc}')
                time.sleep(backoff)
        logger.error(f'{period}: giving up after {self.MAX_RETRIES} attempts')
        self.failed_periods.append(period)
        return [], False

    def _determine_periods(self, existing: pd.DataFrame | None) -> list[str]:
        today = date.today()
        # Comtrade publishes Saudi monthly data with a lag of a few months.
        # Probe up to the current month; empty responses are skipped.
        end = pd.Period(os.getenv("COMTRADE_END", f"{today.year}-{today.month:02d}"), freq="M")
        end_period = end.strftime("%Y%m")
        if end_period < self.START_PERIOD:
            raise ValueError("COMTRADE_END must be on or after COMTRADE_START")
        if existing is None or existing.empty:
            return self._month_range(self.START_PERIOD, end_period)
        # Incremental: re-fetch the most recent 3 months (to catch revisions)
        # plus any gap between the last saved month and current month.
        latest = existing['Period'].max()
        latest_dt = pd.to_datetime(str(latest) + '01', format='%Y%m%d')
        refetch_start = (latest_dt - pd.DateOffset(months=3)).strftime('%Y%m')
        return self._month_range(refetch_start, end_period)

    def _load_existing(self) -> pd.DataFrame | None:
        path = ensure_datasets_dir() / BREAKDOWN_FILE
        if not path.exists():
            return None
        try:
            df = pd.read_csv(path)
            df['Period'] = df['Period'].astype(str).str.zfill(6)
            df['HS_Code'] = df['HS_Code'].astype(str).str.zfill(6)
            df['Date'] = pd.to_datetime(df['Date'])
            return df
        except Exception as exc:
            logger.warning(f'Could not read existing file {BREAKDOWN_FILE}: {exc}')
            return None

    def _rows_to_df(self, rows: list[dict]) -> pd.DataFrame:
        partners = self._load_partner_lookup()
        records = []
        for row in rows:
            partner_code = row.get('partnerCode')
            # Skip the aggregate "World" row (it would double-count on sum).
            if partner_code in (None, 0):
                continue
            # Guard against a partner x partner2 cross-tabulation: keep only
            # the partner2-unset rows (the per-partner subtotals).
            if row.get('partner2Code') not in (None, 0):
                continue
            hs_code = str(row.get('cmdCode') or '').zfill(6)
            if hs_code not in CHICKEN_PRODUCTS:
                continue
            net_kg = row.get('netWgt') or 0
            cif = row.get('cifvalue') or row.get('primaryValue') or 0
            if net_kg <= 0 and cif <= 0:
                continue
            period = str(row.get('period'))
            date_val = pd.to_datetime(period + '01', format='%Y%m%d')
            partner_meta = partners.get(int(partner_code), {})
            records.append({
                'Year': date_val.year,
                'Month': date_val.month,
                'Date': date_val,
                'Period': period,
                'HS_Code': hs_code,
                'Product': CHICKEN_PRODUCTS[hs_code],
                'Partner': partner_meta.get('desc') or f'code_{partner_code}',
                'Partner_ISO3': partner_meta.get('iso3'),
                'Partner_Code': int(partner_code),
                'KG_LIQUIDO': float(net_kg),
                'CIF_Value_USD': float(cif),
            })
        if not records:
            return pd.DataFrame()
        df = pd.DataFrame(records)
        df['Price_USD_per_ton'] = (
            df['CIF_Value_USD'] / (df['KG_LIQUIDO'] / 1000.0)
        ).where(df['KG_LIQUIDO'] > 0)
        return df

    @staticmethod
    def build_summary(breakdown: pd.DataFrame) -> pd.DataFrame:
        """Monthly totals per partner country across all chicken products."""
        if breakdown.empty:
            return pd.DataFrame()
        grouped = (
            breakdown.groupby(['Date', 'Period', 'Partner', 'Partner_ISO3'], as_index=False, dropna=False)
            .agg(
                Volume_tons=('KG_LIQUIDO', lambda s: s.sum() / 1000.0),
                CIF_Value_USD=('CIF_Value_USD', 'sum'),
                N_Products=('HS_Code', 'nunique'),
            )
            .sort_values(['Date', 'Partner'])
            .reset_index(drop=True)
        )
        grouped['Price_USD_per_ton'] = (
            grouped['CIF_Value_USD'] / grouped['Volume_tons'].where(grouped['Volume_tons'] > 0)
        )
        return grouped

    def extract(self) -> pd.DataFrame:
        existing = self._load_existing()
        periods = self._determine_periods(existing)
        logger.info(f'Fetching {len(periods)} periods ({periods[0]} → {periods[-1]})')

        all_rows: list[dict] = []
        empty_streak = 0
        for i, period in enumerate(periods, 1):
            rows, ok = self._fetch_period(period)
            logger.info(f'{period} ({i}/{len(periods)}): {len(rows)} rows')
            if rows:
                all_rows.extend(rows)
                empty_streak = 0
            elif not ok:
                # Exhausted retries — unknown, not empty. Don't let it count
                # toward the tail-stop or we would truncate on a network blip.
                empty_streak = 0
            else:
                empty_streak += 1
                # Three empty months at the tail means the rest hasn't been
                # published yet; the year guard keeps the pre-2017 empty run
                # from aborting a full backfill.
                if empty_streak >= 3 and period >= f'{date.today().year}01':
                    logger.info(f'{period}: 3 empty months in a row at tail — stopping')
                    break
        logger.info(f'Fetched {len(all_rows)} raw rows ({len(self.failed_periods)} failed calls)')
        if self.failed_periods:
            logger.warning(
                f'{len(self.failed_periods)} call(s) failed permanently ({self.failed_periods}) — '
                f'this dataset may be missing months. Incremental re-runs only refetch the trailing '
                f'window, so delete {BREAKDOWN_FILE} and re-run to rebuild it fully.'
            )

        new_df = self._rows_to_df(all_rows)

        if existing is not None and not existing.empty:
            refetched_periods = set(new_df['Period'].unique()) if not new_df.empty else set()
            kept = existing[~existing['Period'].isin(refetched_periods)]
            combined = pd.concat([kept, new_df], ignore_index=True)
        else:
            combined = new_df

        if combined.empty:
            logger.warning('No data extracted — nothing saved')
            return combined

        combined = (
            combined.sort_values(['Date', 'HS_Code', 'Partner'])
            .drop_duplicates(subset=['Period', 'HS_Code', 'Partner_Code'], keep='last')
            .reset_index(drop=True)
        )

        save_dataset(combined, BREAKDOWN_FILE, index=False)
        logger.info(
            f'Saved {BREAKDOWN_FILE}: {len(combined)} rows, '
            f'{combined.Date.min().date()} → {combined.Date.max().date()}'
        )

        summary = self.build_summary(combined)
        save_dataset(summary, SUMMARY_FILE, index=False)
        latest_month = summary[summary.Date == summary.Date.max()]
        logger.info(
            f'Saved {SUMMARY_FILE}: {len(summary)} rows, '
            f'latest {summary.Date.max().date()} = '
            f'{latest_month.Volume_tons.sum():,.0f} t / '
            f'USD {latest_month.CIF_Value_USD.sum():,.0f} '
            f'across {len(latest_month)} partners'
        )
        return combined


def run():
    with track_run("sa_chicken_imports_comtrade") as stats:
        extractor = SaudiChickenImportsExtractor()
        breakdown = extractor.extract()
        if breakdown is None or breakdown.empty:
            return breakdown

        bd = breakdown.copy()
        bd["date"] = pd.to_datetime(bd["Date"]).dt.date

        def _dims(row, metric: str) -> dict:
            return {
                "product": str(row["Product"]),
                "hs_code": str(row["HS_Code"]),
                "partner": str(row["Partner"]) if pd.notna(row.get("Partner")) else "",
                "partner_iso3": (row["Partner_ISO3"] or "") if pd.notna(row.get("Partner_ISO3")) else "",
                "metric": metric,
            }

        value_dims = bd.apply(lambda r: _dims(r, "CIF_Value_USD"), axis=1)
        vol_dims = bd.apply(lambda r: _dims(r, "KG_LIQUIDO"), axis=1)
        value_df = bd.assign(value=bd["CIF_Value_USD"], dims=value_dims)[["date", "value", "dims"]]
        vol_df = bd.assign(value=bd["KG_LIQUIDO"], dims=vol_dims)[["date", "value", "dims"]]
        long_bd = pd.concat([value_df, vol_df], ignore_index=True).dropna(subset=["value"])
        if not long_bd.empty:
            result = record_series(long_bd, series_id=DATASET_NAME, run_id=stats["run_id"])
            stats["rows_written"] += result.rows_written
            stats["rows_added"] += result.rows_added
            stats["rows_revised"] += result.rows_revised

        summary = extractor.build_summary(breakdown)
        if not summary.empty:
            sm = summary.copy()
            sm["date"] = pd.to_datetime(sm["Date"]).dt.date
            records = []
            for col in ["Volume_tons", "CIF_Value_USD", "Price_USD_per_ton"]:
                chunk = sm[["date", "Partner", "Partner_ISO3", col]].copy()
                chunk["value"] = pd.to_numeric(chunk[col], errors="coerce")
                chunk["dims"] = [
                    {
                        "partner": str(p),
                        "partner_iso3": (i or "") if pd.notna(i) else "",
                        "metric": col,
                    }
                    for p, i in zip(chunk["Partner"], chunk["Partner_ISO3"])
                ]
                records.append(chunk[["date", "value", "dims"]])
            long_sm = pd.concat(records, ignore_index=True).dropna(subset=["value"])
            if not long_sm.empty:
                result_sm = record_series(long_sm, series_id=f'{DATASET_NAME}_SUMMARY', run_id=stats["run_id"])
                stats["rows_written"] += result_sm.rows_written
                stats["rows_added"] += result_sm.rows_added
                stats["rows_revised"] += result_sm.rows_revised
        return breakdown


def main():
    run()


if __name__ == '__main__':
    main()
