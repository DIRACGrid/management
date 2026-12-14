# HS23 table generator

Script that generates the pre-aggregated snapshot of the HEPiX benchmark results bundled with DIRACCommon
(`dirac-common/src/DIRACCommon/WorkloadManagementSystem/Client/data/HS23scores.csv`), plus its tests.

The sources are the HEPiX HS23 results (`HS23scores.csv` and `jobprobes_withHS23.csv`) and the legacy
HS06 result pages, whose scores count one to one as HS23 (the WLCG convention). The DIRAC repository
runs the script nightly (`.github/workflows/hs23-table-update.yml`): it downloads the sources,
validates them (broken rows and the results of virtual machines are skipped and reported), aggregates
them to one entry per (normalized CPU model, SMT state, source) with a `# Meas`-weighted mean of
`Score/Ncores` (the two HS23 files are distinct sources, `HS23` and `HS23-jobprobes`, as the job
probes in WLCG job slots score a model differently from the dedicated benchmarks), and writes a CSV by
default (provenance header, one row per entry; `--format json` writes the same table as JSON),
deterministic for given input content. Model names are matched
ignoring spaces, vendor words, the clock frequency and the number of cores, so that the variants of a
model name collapse onto one entry. DIRAC then opens or updates a PR
whenever the derived table changed — new CPU models or score changes — never merged automatically.
The DIRAC PR targets `integration`: the `auto/hs23-table-update` branch is a bot branch in a fork of
the repository, and the refresh PR runs the repository's CI (a scheduled run cannot open a PR that
triggers `pull_request` checks on its own).

Context: DIRACGrid/DIRAC#8871 (issue) and DIRACGrid/DIRAC#8870 (PR).

## Usage

The environment is a Pixi project (`pixi.toml`, locked in `pixi.lock`):

```bash
pixi install
pixi run hs23 --output HS23scores.csv  # `pixi run -e generate hs23 ...` from anywhere
# offline: --source-file URL=PATH per source instead of downloading it
```

## Tests

```bash
pixi run -e test run-tests
```

`normalize_cpu_model` must stay in sync with
`DIRAC.WorkloadManagementSystem.Client.HS23Table.normalizeCpuModel`: DIRAC's tests check that its
normalization gives the key of every row of the bundled table from its `original` model string, and
DIRAC additionally matches on the original strings as a safety net.
