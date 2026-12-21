# Deployment Environments

Recorded read-only on 2026-12-21 (versions only; host names are kept in the
private site repository).

## Edge collector — B49

- Python: `3.11.2`
- Packages (`pip freeze`):
  - `certifi==2026.7.22`
  - `charset-normalizer==3.4.9`
  - `idna==3.18`
  - `paho-mqtt==2.1.0`
  - `PyYAML==6.0.3`
  - `requests==2.34.2`
  - `urllib3==2.7.0`

## Edge collector — B52

- Python: `3.11.2`
- Packages (`pip freeze`):
  - `certifi==2026.7.22`
  - `charset-normalizer==3.4.9`
  - `idna==3.18`
  - `paho-mqtt==2.1.0`
  - `PyYAML==6.0.3`
  - `requests==2.34.2`
  - `urllib3==2.7.0`

## Server bridge / rollups

- Python: `3.12.3`
- Packages (`pip freeze`):
  - `paho-mqtt==2.1.0`
  - `PyMySQL==1.2.0`
  - `PyYAML==6.0.3`

## Minimum supported Python

`requires-python = ">=3.11"` (matches the oldest deployed edge runtime).
CI tests Python `3.11`, `3.12`, `3.13`, and `3.14`.
