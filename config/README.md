# Samples

What a site starts from: copy what you need into the `config/` of its own repository (the only
one installed on the edge computer).

- `config.sample.yaml`: copy to `config.yaml` (never committed) and fill in.
- `alerts.sample.yaml`: messages an operator shows on the pages by hand.
- `profiles/household_fr2007_2750kwh.csv.gz`: a household's load over one year, replayed by
  `signals/household.py` for a lab without occupants; source and licence in
  [profiles/README.md](profiles/README.md).

The devices, strategies and page definitions of a site are in its own repository. Complete
examples: [tests/fixtures/sites/](../tests/fixtures/sites/) (`demo`, `local`, and two real
installations in `campus`).
