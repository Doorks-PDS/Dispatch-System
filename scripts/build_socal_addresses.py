"""Build the offline street-range index from TIGER/Line ADDRFEAT county ZIPs and GeoNames US.zip.
Pass a download directory with <FIPS>.zip for each county below and uszip.zip.
Snapshots and attribution are documented alongside the generated index.
"""

import collections
import gzip
import json
from pathlib import Path
import re
import struct
import sys
import zipfile

COUNTIES = "06073 06059 06065 06037 06071 06111 06025 06083 06029 06079".split()
OUTPUT = Path(__file__).resolve().parents[1] / "app/resources/socal"


def records(archive):
    with (
        zipfile.ZipFile(archive) as z,
        z.open(next(n for n in z.namelist() if n.endswith(".dbf"))) as db,
    ):
        header = db.read(32)
        count, header_len, row_len = struct.unpack_from("<IHH", header, 4)
        cols = db.read(header_len - 32)
        offsets = {}
        start = 1
        for i in range(0, len(cols) - 1, 32):
            name = cols[i : i + 11].split(b"\0")[0].decode()
            width = cols[i + 16]
            offsets[name] = slice(start, start + width)
            start += width
        fields = [
            offsets[k]
            for k in (
                "FULLNAME",
                "LFROMHN",
                "LTOHN",
                "ZIPL",
                "PARITYL",
                "RFROMHN",
                "RTOHN",
                "ZIPR",
                "PARITYR",
            )
        ]
        for _ in range(count):
            row = db.read(row_len)
            if row[:1] == b" ":
                yield [row[col].strip().decode("utf8", "replace") for col in fields]


def build(source):
    with zipfile.ZipFile(source / "uszip.zip") as z:
        lines = (line.decode().split("\t") for line in z.open("US.txt"))
        cities = {row[1]: row[2] for row in lines if row[4] == "CA"}
    groups = collections.defaultdict(set)
    for rank, county in enumerate(COUNTIES):
        for street, *sides in records(source / (county + ".zip")):
            if not street or not re.fullmatch(r"[A-Za-z0-9].*", street):
                continue
            for lo, hi, zipcode, parity in (sides[:4], sides[4:]):
                if not zipcode or not lo.isdigit() or not hi.isdigit():
                    continue
                bounds = sorted((int(lo), int(hi)))
                if not bounds[0]:
                    continue
                groups[(street, zipcode, parity, rank)].add(tuple(bounds))
    shards = collections.defaultdict(list)
    for (street, zipcode, parity, rank), ranges in sorted(groups.items()):
        merged = []
        for lo, hi in sorted(ranges):
            if merged and lo <= merged[-1] + (2 if parity in ("E", "O") else 1):
                merged[-1] = max(hi, merged[-1])
            else:
                merged.extend((lo, hi))
        base = re.sub(r"^(?:N|S|W|E|NE|NW|SE|SW)\s+", "", street, flags=re.I)
        shards[base[0].lower()].append(
            (street, cities.get(zipcode, ""), zipcode, parity, rank, merged)
        )
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for char, rows in shards.items():
        (OUTPUT / (char + ".json.gz")).write_bytes(
            gzip.compress(
                json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode(),
                mtime=0,
            )
        )
    print(
        f"{len(groups):,} street / ZIP / parity / county combinations in {len(shards)} shards"
    )


if __name__ == "__main__":
    build(Path(sys.argv[1]))
