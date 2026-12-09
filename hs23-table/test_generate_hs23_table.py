"""Tests for the HS23 table generator"""

import csv
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import generate_hs23_table  # noqa: E402

CSV = """CPU,SMT enabled,# Meas,Score/Ncores,first_date,last_date
AMD EPYC 7302 16-Core Processor,0,336,23.9,2023-05-09,2023-06-27
AMD EPYC 7302 16-Core Processor,1,182,15.3,2023-02-22,2023-08-11
AMD EPYC 7302 16-Core Processor,1,11,15.8,2023-03-19,2023-03-21
AMD EPYC 7302 16-Core Processor,1,0,15.0,2026-08-13,2026-08-13
INTEL(R) XEON(R) GOLD 6530,0,21,27.6,2026-04-20,2026-04-22
broken,row,here,
"""

# The jobprobes file has the same columns, float-formatted values, ISO8601 dates,
# and often many more measurements of the same models than HS23scores
JOBPROBES = """CPU,SMT enabled,# Meas,Score/Ncores,first_date,last_date
AMD EPYC 7302,1.0,3460,17.0,2023-08-28T16:58:24Z,2025-10-30T22:12:43Z
AMD EPYC 7302,0.0,20,23.7,2023-08-12T04:59:26Z,2024-07-21T08:18:37Z
QEMU Virtual CPU version 2.5+,0.0,34,16.8,2023-01-01T00:00:00Z,2023-01-02T00:00:00Z
"""

# A legacy HS06 results page: the HS06 score counts one to one as HS23
HS06_PAGE = """<html><table>
<tr><th>CPU</th><th>HS06</th><th>Clock speed (MHz)</th><th>Cache</th><th>Cores (runs)</th><th>Site</th></tr>
<tr><td>Intel Xeon E5-2660v3</td><td>488</td><td>2600</td><td>5120+51200</td><td>40 HT on</td><td>GridKa</td></tr>
<tr><td>AMD Opteron 6272</td><td>244.8</td><td>2100</td><td>65536</td><td>32</td><td>INFN</td></tr>
<tr><td>Intel Xeon E5 2660</td><td>263.65</td><td>2200</td><td>4096</td><td>16 HT OFF</td><td>INFN</td></tr>
<tr><td>a broken row</td><td>no score</td><td>2200</td><td>4096</td><td>16</td><td>INFN</td></tr>
</table></html>"""

SOURCES = [
    ("https://example.org/HS23scores.csv", CSV),
    ("https://example.org/jobprobes_withHS23.csv", JOBPROBES),
    ("https://example.org/sl7-x86_64-gcc48.html", HS06_PAGE),
]


@pytest.fixture
def table():
    return generate_hs23_table.build_table(SOURCES)[0]


def test_parse_hs23_csv_skips_anomalies():
    rowsCsv, anomaliesCsv = generate_hs23_table.parse_hs23_csv(CSV)
    rowsProbes, anomaliesProbes = generate_hs23_table.parse_hs23_csv(JOBPROBES, "HS23-jobprobes")
    rows, anomalies = rowsCsv + rowsProbes, anomaliesCsv + anomaliesProbes
    # the QEMU row is a virtual machine, skipped and reported
    assert len(rows) == 7
    assert len(anomalies) == 2
    assert anomalies[0][1] == "broken"
    assert anomalies[1] == ("virtual machine model", "QEMU Virtual CPU version 2.5+")
    # jobprobes dates are normalized to the format of HS23scores
    assert rows[5]["first_date"] == "2023-08-28 16:58:24"
    assert rows[5]["SMT"] == 1
    assert {row["Source"] for row in rowsCsv} == {"HS23"}
    assert {row["Source"] for row in rowsProbes} == {"HS23-jobprobes"}


def test_parse_hs23_csv_missing_column():
    with pytest.raises(ValueError, match="missing the required column"):
        generate_hs23_table.parse_hs23_csv("CPU\nAMD EPYC\n")


def test_parse_hs06_page():
    rows, anomalies = generate_hs23_table.parse_hs06_page(HS06_PAGE)
    assert len(anomalies) == 1
    assert [row["CPU"] for row in rows] == ["Intel Xeon E5-2660v3", "AMD Opteron 6272", "Intel Xeon E5 2660"]
    # HS06 per run, one run per core
    assert [round(row["ScorePerCore"], 2) for row in rows] == [12.2, 7.65, 16.48]
    assert [row["SMT"] for row in rows] == [1, None, 0]
    assert set(row["Source"] for row in rows) == {"HS06"}


def test_aggregate_weighted_mean(table):
    # (182 x 15.3 + 11 x 15.8 + 1 x 15.0) / 194, the row with no measurement count weighing 1
    entry = next(e for e in table["models"]["EPYC7302"] if e["smt"] == 1 and e["source"] == "HS23")
    assert entry["score_per_core"] == 15.3
    assert entry["measurements"] == 193
    assert entry["rows"] == 3
    assert entry["first_date"] == "2023-02-22"
    assert entry["last_date"] == "2026-08-13"
    assert entry["original"] == "AMD EPYC 7302 16-Core Processor"


def test_aggregate_jobprobes_apart(table):
    # the job probes are a source of their own, not pooled with the dedicated benchmarks
    entries = {(e["source"], e["smt"]): e for e in table["models"]["EPYC7302"]}
    assert set(entries) == {("HS23", 0), ("HS23", 1), ("HS23-jobprobes", 0), ("HS23-jobprobes", 1)}
    entry = entries[("HS23-jobprobes", 1)]
    assert entry["score_per_core"] == 17.0
    assert entry["measurements"] == 3460
    assert entry["original"] == "AMD EPYC 7302"


def test_unknown_hs23_file():
    with pytest.raises(ValueError, match="Unknown HEPiX HS23 results file"):
        generate_hs23_table.build_table([("https://example.org/other.csv", CSV)])


def test_aggregate_one_entry_per_key(table):
    # the models are keyed by normalized model name, sorted, and each has one entry per
    # (SMT state, source), sorted with the SMT state unknown last
    flat = [(name, e["source"], e["smt"]) for name, modelEntries in table["models"].items() for e in modelEntries]
    assert len(flat) == len(set(flat)) == 8
    assert flat == sorted(flat, key=lambda k: (k[0], k[1], k[2] is None, k[2] or 0))
    assert list(table["models"]) == sorted(table["models"])


def test_hs06_counts_one_to_one_as_hs23(table):
    entry = table["models"]["E5-2660V3"][0]
    assert entry["source"] == "HS06"
    assert entry["score_per_core"] == 12.2


def test_header_fields(table):
    assert [source["url"] for source in table["sources"]] == [url for url, _ in SOURCES]
    assert all(source["hash"].startswith("sha256:") for source in table["sources"])
    assert table["data_as_of"] == "2026-08-13"


def test_deterministic_output():
    first = generate_hs23_table.build_table(SOURCES)[0]
    second = generate_hs23_table.build_table(SOURCES)[0]
    assert json.dumps(first, indent=2) == json.dumps(second, indent=2)


def test_write_csv(table, tmp_path):
    path = tmp_path / "HS23scores.csv"
    generate_hs23_table.write_csv(table, path)
    text = path.read_text()
    # the provenance header: the data-as-of date, then one line per source with its hash
    lines = text.splitlines()
    assert lines[0] == "# HEPiX benchmark results of 2026-08-13"
    assert lines[1].startswith("# https://example.org/HS23scores.csv sha256:")
    assert [line.split()[1] for line in lines[2:4]] == [
        "https://example.org/jobprobes_withHS23.csv",
        "https://example.org/sl7-x86_64-gcc48.html",
    ]
    # one row per entry
    rows = list(csv.DictReader(line for line in lines if not line.startswith("#")))
    assert len(rows) == 8
    entry = next(row for row in rows if row["cpu"] == "EPYC7302" and row["smt"] == "0" and row["source"] == "HS23")
    assert entry == {
        "cpu": "EPYC7302",
        "source": "HS23",
        "smt": "0",
        "score_per_core": "23.9",
        "measurements": "336",
        "rows": "1",
        "first_date": "2023-05-09",
        "last_date": "2023-06-27",
        "original": "AMD EPYC 7302 16-Core Processor",
    }
    # an unknown SMT state (only in the HS06 tables) is an empty field
    assert next(row for row in rows if row["cpu"] == "OPTERON6272")["smt"] == ""


def test_write_json(table, tmp_path):
    path = tmp_path / "HS23scores.json"
    generate_hs23_table.write_json(table, path)
    assert json.loads(path.read_text()) == table


def test_normalize_merges_name_variants():
    names = [
        "Intel(R) Xeon(R) CPU E5-2630 v4 @ 2.20GHz",
        # Until about 2020 the Bookkeeping stored the names without spaces
        "Intel(R)Xeon(R)CPUE5-2630v4@2.20GHz",
        "Intel Xeon E5-2630v4",
    ]
    assert {generate_hs23_table.normalize_cpu_model(name) for name in names} == {"E5-2630V4"}
    assert generate_hs23_table.normalize_cpu_model("AMD EPYC 7302 16-Core Processor") == "EPYC7302"
    assert generate_hs23_table.normalize_cpu_model("AMD EPYC 7302") == "EPYC7302"
    # The first version of the E5-2670 has a 0 instead of v1
    assert generate_hs23_table.normalize_cpu_model("Intel(R) Xeon(R) CPU E5-2670 0 @ 2.60GHz") == "E5-2670"
    for name in ["AMD EPYC 7551P 32-Core Processor", "AMDEPYC7551P32-CoreProcessor", "AMD EPYC 7551P"]:
        assert generate_hs23_table.normalize_cpu_model(name) == "EPYC7551P"


def test_normalize_idempotent():
    # a key normalizes to itself; DIRAC's tests check that its HS23Table.normalizeCpuModel gives
    # the key of every row of the bundled table from its original model string
    models = [
        "Intel(R) Xeon(R) CPU E5-2630 v3 @ 2.40GHz",
        "INTEL(R) XEON(R) GOLD 6530",
        "Intel (R) Xeon (R) CPU Max 9462",
        "Intel(R) Xeon(R) CPU           E5520  @ 2.27GHz",
        "AMD EPYC 7302 16-Core Processor",
        "Intel(R) Xeon(R) CPU E5-2670 0 @ 2.60GHz",
    ]
    for model in models:
        key = generate_hs23_table.normalize_cpu_model(model)
        assert generate_hs23_table.normalize_cpu_model(key) == key
