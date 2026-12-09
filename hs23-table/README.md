# HS23 table generator

Script that generates the pre-aggregated snapshot of the HEPiX benchmark results bundled with DIRACCommon
(`dirac-common/src/DIRACCommon/WorkloadManagementSystem/Client/data/HS23scores.csv`), plus its tests.

The sources are the HEPiX HS23 results (`HS23scores.csv` and `jobprobes_withHS23.csv`) and the legacy
HS06 result pages, whose scores count one to one as HS23 (the WLCG convention). The DIRAC repository
runs the script nightly (`.github/workflows/hs23-table-update.yml`): it downloads the sources,
validates them (broken rows and the results of virtual machines are skipped and reported), aggregates
them to one entry per (normalized CPU model, SMT state, source) with a `# Meas`-weighted mean of
`Score/Ncores`, and writes a CSV by default (provenance header, one row per entry; `--format json`
writes the same table as JSON), deterministic for given input content. Model names are matched
ignoring spaces, vendor words, the clock frequency and the number of cores, so that the variants of a
model name collapse onto one entry. DIRAC then opens or updates a PR
whenever the derived table changed — new CPU models or score changes — never merged automatically.

Context: DIRACGrid/DIRAC#8871 (issue) and DIRACGrid/DIRAC#8870 (PR), ADR
`docs/adr/0001-hs23-cpu-power-from-hepix-table.md` in the DIRAC repository.

## Usage

```bash
python generate_hs23_table.py --output HS23scores.json
python generate_hs23_table.py --source-file URL=PATH --output HS23scores.json  # offline
```

## Tests

```bash
pytest hs23-table/test_generate_hs23_table.py
```

One test pins `normalize_cpu_model` to be idempotent and in sync with
`DIRAC.WorkloadManagementSystem.Client.HS23Table.normalizeCpuModel` — the two implementations must
not drift (DIRAC additionally matches on the original CSV strings as a safety net).
