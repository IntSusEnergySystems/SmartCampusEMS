# Load Profiles

## `household_fr2007_2750kwh.csv.gz`

- **Content:** Synthetic household demand, 1 value per minute (W), 365 days × 1440 rows, starting Mon 2007-01-01 00:00 (local time, no DST).
- **Source:** UCI Machine Learning Repository — *Individual household electric power consumption* (Sceaux, France), year 2007 (`global_active_power`), extracted from `TimeSeries_fr_1min.pickle` (JRC self-consumption study), scaled ×0.2824 to 2 750 kWh/year.
- **License:** CC BY 4.0 (Hebrail, G. & Berard, A., 2012. *Individual household electric power consumption*. UCI Machine Learning Repository. https://doi.org/10.24432/C58K54).
- **Used by:** `src/smartcampus_ems/signals/household.py` (weekday-aligned to the current year).
