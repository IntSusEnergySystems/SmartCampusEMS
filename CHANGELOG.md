# Changelog

Every release lists its production impact (ROADMAP.md, § 11): database
migrations, edge restart, bridge update, web change, site changes required.

## Unreleased

### Added
- Import of the generic EMS from the private smartcampus repository at commit
  `858a4f43b2bf` (2026-12-20): collector, drivers, strategy runtime, bridge,
  rollups, web pages and their PHP API, the EMS schema migrations, generic
  documentation, and reference copies of the B49/B52 site files for the tests.
  115 files; `tools/import_manifest.tsv` lists each one with its source and
  checksum. Two documents were redacted (control-page credentials).
- Tools: `import_from_smartcampus.py`, `check_upstream.sh`, `check_public.py`
  (with `--strict`: fails on any WARN outside `tools/public_allowlist.txt`),
  `web_snapshot.py` (shape comparison tolerates `null` values and empty lists),
  `test.sh`.
- ROADMAP.md: the plan up to the cut-over and the refactoring releases,
  corrected after an independent review against both repositories.

### Changed
- `.gitignore`: test files in sub-folders of `tests/` are no longer ignored;
  `snap/` (web snapshots) is ignored.

### Production impact
None: nothing is deployed from this repository yet.
