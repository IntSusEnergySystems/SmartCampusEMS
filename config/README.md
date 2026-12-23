# Reference site files

The files in this folder are **copies** of the configuration of the two Smart
Campus sites, B49 (a domestic lab: PV, home battery, bidirectional DC charger)
and B52 (a university building: PV, Sigenstack battery, DC and AC chargers).
They were imported on 2026-12-20 from the private smartcampus repository.

They serve two purposes:

- **tests**: many tests in `tests/` load them (`devices.b49.yaml`,
  `devices.b52.yaml`, the override samples, the sample strategies), so that a
  change to the core is checked against two real installations;
- **examples**: they show what a site configuration looks like: the devices
  (`devices.<site>.yaml`), and what the web pages show (`web.<site>.yaml`,
  [docs/web_config.md](../docs/web_config.md)).

They are **not** what runs on the sites. The authoritative site files live in
each site's own repository (for B49 and B52: `smartcampus/EMS/config/`, private),
together with the real control strategies, which are not published here.

When a site file changes in a way the tests should follow, copy it here again,
replace SSH aliases by placeholders, and run `python3 tools/check_public.py --strict`.

`profiles/household_fr2007_2750kwh.csv.gz` is the one-year household load
profile replayed by `signals/household.py` (B49 is a lab house without
occupants); source and licence in [profiles/README.md](profiles/README.md).
