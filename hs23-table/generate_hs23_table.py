#!/usr/bin/env python
"""Generate the pre-aggregated HS23 score table shipped with DIRAC.

Downloads the HEPiX benchmark results -- the HEPScore23 scores CSVs
(``HS23scores.csv`` and ``jobprobes_withHS23.csv``) plus the legacy HS06 result
pages, whose scores count one to one as HS23 (the WLCG convention) -- validates
them, aggregates them to one entry per (normalized CPU model, SMT state, source)
and writes the table that DIRAC bundles as
``dirac-common/src/DIRACCommon/WorkloadManagementSystem/Client/data/HS23scores.csv``.
The default output format is CSV (see ``write_csv``); ``--format json`` writes the
same table as JSON instead.

Each file is a source of its own: ``HS23`` (the dedicated benchmarks of
``HS23scores.csv``), ``HS23-jobprobes`` (the benchmarking jobs in WLCG job slots
of ``jobprobes_withHS23.csv``) and ``HS06`` (the legacy pages). The job probes
run on shared production nodes and score a model consistently differently from
the dedicated benchmarks, and they hold most of the measurements, so pooling
them would let them override the dedicated results; DIRAC prefers ``HS23``,
then ``HS23-jobprobes``, then ``HS06``.

The aggregation is a ``# Meas``-weighted mean of ``Score/Ncores`` over all rows
matching the key, mirroring what the HEPiX table publishes per server. Model
names are matched ignoring spaces, vendor words, the clock frequency and the
number of cores, so that the variants of a model name collapse onto one entry.
The results of virtual machines (QEMU,
KVM, ...) are excluded: their model name doesn't tell the CPU of the host, so
the score of one of them doesn't apply to the others.

Usage:
    python generate_hs23_table.py --output HS23scores.csv
    python generate_hs23_table.py --source-file URL=PATH --output HS23scores.csv  # offline

The output is deterministic for given input content (sorted entries, stable
model-string choice), so a plain diff tells whether anything changed.
"""

import argparse
import csv
import hashlib
import html
import io
import json
import re
import sys
from pathlib import Path

import requests

DEFAULT_HS23_URLS = [
    "https://raw.githubusercontent.com/HEPiX-Forum/hepix-forum.github.io/master/_data/HS23scores.csv",
    "https://raw.githubusercontent.com/HEPiX-Forum/hepix-forum.github.io/master/_data/jobprobes_withHS23.csv",
]
# HS06 results of older CPU models, which count one to one as HS23 (the WLCG convention)
DEFAULT_HS06_URLS = [
    f"https://w3.hepix.org/benchmarking/{page}.html"
    for page in ["sl7-x86_64-gcc48", "sl6-x86_64-gcc48", "sl6-x86_64-gcc44", "sl5-x86_64-gcc446"]
]

REQUIRED_HS23_COLUMNS = ("CPU", "SMT enabled", "Score/Ncores", "# Meas")

# The source of the rows of a HEPiX HS23 results CSV, by file name: the job probes are
# kept apart from the dedicated benchmarks (see the module docstring)
HS23_SOURCES = {"HS23scores.csv": "HS23", "jobprobes_withHS23.csv": "HS23-jobprobes"}

# The columns of the CSV output, in the order of the rows (see write_csv)
CSV_COLUMNS = [
    "cpu",
    "source",
    "smt",
    "score_per_core",
    "measurements",
    "rows",
    "first_date",
    "last_date",
    "original",
]

# The model name of a virtual machine doesn't tell the CPU of the host, so the HEPiX
# results of one of them don't apply to the others
VIRTUAL_CPU_MODEL = re.compile(r"QEMU|KVM|Virtual|Processor ?\(|EPYC-|12xx|E56xx|Corei79xx|Core i7 9xx", re.I)


def normalize_cpu_model(model):
    """Normalize a CPU model string for use as lookup key.

    Names match when they agree apart from spaces, vendor words, the clock
    frequency and the number of cores, e.g. ``Intel(R) Xeon(R) CPU E5-2630 v4
    @ 2.20GHz``, ``Intel Xeon E5-2630v4`` and their space-less variant are one
    key. Must stay in sync with
    ``DIRAC.WorkloadManagementSystem.Client.HS23Table.normalizeCpuModel``.
    """
    # The number of cores of AMD models, e.g. "AMD EPYC 7302 16-Core Processor"
    key = re.sub(r"\s+\d+-CORE\b", "", str(model).upper())
    key = re.sub(r"\s+", "", key)
    key = re.sub(r"\(R\)|\(TM\)|@.*$|CPU|PROCESSOR|INTEL|XEON|AMD", "", key)
    # Without spaces the number of cores follows the model number, e.g. "EPYC7551P32-CORE"
    key = re.sub(r"(\d{4}[A-Z]*)\d{1,3}-CORE$", r"\1", key)
    key = re.sub(r"\d+-CORE$", "", key)
    # "E5-2670 0" is the first version of the E5-2670
    key = re.sub(r"^(E5-\d{4}[A-Z]?)0$", r"\1", key)
    return key.strip("-")


def _normalize_date(date):
    """Normalize a date of the HEPiX results (jobprobes uses ISO8601) to the
    ``YYYY-MM-DD HH:MM:SS`` format of the HS23scores CSV, so that dates compare."""
    date = (date or "").strip()
    if date.endswith("Z"):
        date = date[:-1]
    return date.replace("T", " ")


def parse_hs23_csv(text, source="HS23"):
    """Parse a HEPiX HS23 results CSV (``HS23scores.csv`` or
    ``jobprobes_withHS23.csv``, same columns), skipping and reporting unparsable
    rows and the results of virtual machines.

    :param source: the source of the rows, see ``HS23_SOURCES``

    :return: (rows, anomalies) with rows a list of dicts and anomalies a list
             of (reason, raw row) tuples
    """
    rows, anomalies = [], []
    reader = csv.DictReader(io.StringIO(text))
    missing = [column for column in REQUIRED_HS23_COLUMNS if column not in (reader.fieldnames or [])]
    if missing:
        raise ValueError(f"CSV is missing the required column(s): {', '.join(missing)}")

    for raw in reader:
        cpu = (raw.get("CPU") or "").strip()
        if VIRTUAL_CPU_MODEL.search(cpu):
            anomalies.append(("virtual machine model", cpu))
            continue
        try:
            smt = int(float(raw["SMT enabled"]))
            scorePerCore = float(raw["Score/Ncores"])
            measurements = int(float(raw["# Meas"] or 0))
            if not cpu or smt not in (0, 1) or scorePerCore <= 0 or measurements < 0:
                raise ValueError("out-of-range value")
            rows.append(
                {
                    "CPU": cpu,
                    "SMT": smt,
                    "Source": source,
                    "ScorePerCore": scorePerCore,
                    "Measurements": measurements,
                    "first_date": _normalize_date(raw.get("first_date")),
                    "last_date": _normalize_date(raw.get("last_date")),
                }
            )
        except (KeyError, TypeError, ValueError) as err:
            anomalies.append((str(err), raw.get("CPU", raw)))
    return rows, anomalies


def parse_hs06_page(page):
    """Parse a legacy HEPiX HS06 results page (HTML table, one row per machine).

    The HS06 score of a machine counts one to one as HS23 (the WLCG convention);
    per logical core it is HS06 divided by the number of runs. The SMT state is
    only known when the cores column says "HT on" or "HT off".

    :return: (rows, anomalies), see parse_hs23_csv
    """
    rows, anomalies = [], []
    for rawRow in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S):
        cells = [
            html.unescape(re.sub(r"<[^>]+>", "", cell)).strip()
            for cell in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", rawRow, re.S)
        ]
        try:
            # CPU, HS06, clock speed, cache size, cores (runs) e.g. "40 HT on", ...
            if len(cells) < 5 or cells[0] == "CPU":
                continue  # not a result row
            if not re.fullmatch(r"[\d.]+", cells[1]):
                raise ValueError("no HS06 score")
            runs = re.match(r"\d+", cells[4])
            if not runs or int(runs.group()) == 0:
                raise ValueError("no core count")
            ht = re.search(r"HT\s*(on|off)", cells[4], re.I)
            rows.append(
                {
                    "CPU": cells[0],
                    "SMT": None if ht is None else int(ht.group(1).lower() == "on"),
                    "Source": "HS06",
                    "ScorePerCore": float(cells[1]) / int(runs.group()),
                    "Measurements": 1,
                    "first_date": "",
                    "last_date": "",
                }
            )
        except ValueError as err:
            anomalies.append((str(err), cells[0] if cells else rawRow))
    return rows, anomalies


def aggregate(rows):
    """Combine the rows into one entry per (normalized model, SMT state, source), grouped in a
    dict keyed by the normalized model name, so that lookups are direct.

    The per-core score is the ``# Meas``-weighted mean of ``Score/Ncores`` (rows
    with no measurement count weigh 1). The ``original`` model string kept for
    auditability is the shortest one seen, ties broken lexicographically, so
    that the output is deterministic.
    """
    groups = {}
    for row in rows:
        key = (normalize_cpu_model(row["CPU"]), row["SMT"], row["Source"])
        group = groups.setdefault(
            key,
            {
                "model": key[0],
                "original": row["CPU"],
                "smt": key[1],
                "source": key[2],
                "weightedScore": 0.0,
                "weightSum": 0.0,
                "measurements": 0,
                "rows": 0,
                "first_date": "",
                "last_date": "",
            },
        )
        weight = float(row["Measurements"]) or 1.0
        group["weightedScore"] += weight * row["ScorePerCore"]
        group["weightSum"] += weight
        group["measurements"] += row["Measurements"]
        group["rows"] += 1
        if not group["first_date"] or (row["first_date"] and row["first_date"] < group["first_date"]):
            group["first_date"] = row["first_date"]
        if not group["last_date"] or (row["last_date"] and row["last_date"] > group["last_date"]):
            group["last_date"] = row["last_date"]
        if (len(row["CPU"]), row["CPU"]) < (len(group["original"]), group["original"]):
            group["original"] = row["CPU"]

    models = {}
    for group in sorted(groups.values(), key=lambda g: (g["model"], g["source"], g["smt"] is None, g["smt"] or 0)):
        models.setdefault(group["model"], []).append(
            {
                "original": group["original"],
                "smt": group["smt"],
                "source": group["source"],
                "score_per_core": round(group["weightedScore"] / group["weightSum"], 1),
                "measurements": group["measurements"],
                "rows": group["rows"],
                "first_date": group["first_date"],
                "last_date": group["last_date"],
            }
        )
    return {name: models[name] for name in sorted(models)}


def build_table(sources):
    """Build the output table dict from (url, text) sources.

    A source ending in ``.html`` is a legacy HS06 results page, anything else a
    HEPiX HS23 results CSV, whose source is told by its file name (``HS23_SOURCES``).
    """
    rows, anomalies = [], []
    for url, text in sources:
        if url.endswith(".html"):
            parsedRows, skippedRows = parse_hs06_page(text)
        else:
            fileName = url.rsplit("/", 1)[-1]
            if fileName not in HS23_SOURCES:
                raise ValueError(f"Unknown HEPiX HS23 results file: {url}")
            parsedRows, skippedRows = parse_hs23_csv(text, HS23_SOURCES[fileName])
        rows.extend(parsedRows)
        anomalies.extend(skippedRows)
    if not rows:
        raise ValueError("No parsable row in the sources")
    models = aggregate(rows)
    entries = [entry for modelEntries in models.values() for entry in modelEntries]
    return {
        "sources": [
            {"url": url, "hash": "sha256:" + hashlib.sha256(text.encode()).hexdigest()} for url, text in sources
        ],
        "data_as_of": max((entry["last_date"] for entry in entries if entry["last_date"]), default=""),
        "models": models,
    }, anomalies


def write_csv(table, output):
    """Write the table as CSV, the format of the ``hs23_reference.csv`` of LHCbDIRAC: a
    provenance header (one comment line with the data-as-of date, one per source with its
    content hash), then one row per (normalized model, SMT state, source)."""
    with output.open("w", newline="") as file:
        file.write(f"# HEPiX benchmark results of {table['data_as_of']}\n")
        for source in table["sources"]:
            file.write(f"# {source['url']} {source['hash']}\n")
        writer = csv.writer(file)
        writer.writerow(CSV_COLUMNS)
        for name, modelEntries in table["models"].items():
            for entry in modelEntries:
                writer.writerow(
                    [
                        name,
                        entry["source"],
                        entry["smt"] if entry["smt"] is not None else "",
                        entry["score_per_core"],
                        entry["measurements"],
                        entry["rows"],
                        entry["first_date"],
                        entry["last_date"],
                        entry["original"],
                    ]
                )


def write_json(table, output):
    """Write the table as JSON: a dict keyed by normalized model name, each model with its
    entries per SMT state and source."""
    output.write_text(json.dumps(table, indent=2, ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source-file",
        action="append",
        default=[],
        metavar="URL=PATH",
        help="read the source at URL from this file instead of downloading it",
    )
    parser.add_argument("--output", required=True, help="path of the file to write")
    parser.add_argument("--format", choices=("csv", "json"), default="csv", help="format of the output")
    args = parser.parse_args()

    given = dict(source.split("=", 1) for source in args.source_file)
    sources = []
    for url in DEFAULT_HS23_URLS + DEFAULT_HS06_URLS:
        if url in given:
            # no newline translation, so that the content hash is the one of the download
            text = Path(given[url]).read_bytes().decode()
        else:
            response = requests.get(url, timeout=120)
            response.raise_for_status()
            text = response.text
        sources.append((url, text))

    table, anomalies = build_table(sources)
    for reason, cpu in anomalies:
        print(f"ANOMALY: skipping row ({reason}): {cpu}", file=sys.stderr)

    output = Path(args.output)
    if args.format == "json":
        write_json(table, output)
    else:
        write_csv(table, output)
    perSource = {}
    entries = 0
    for modelEntries in table["models"].values():
        for entry in modelEntries:
            entries += 1
            perSource[entry["source"]] = perSource.get(entry["source"], 0) + entry["rows"]
    print(
        f"Wrote {len(table['models'])} models ({entries} entries, {perSource}) to {output},"
        f" data as of {table['data_as_of']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
