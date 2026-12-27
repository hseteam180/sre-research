"""Atomic annotations on the verified management copy of native reports."""

import csv
import json
import os
import stat
import tempfile


def json_file(path, data):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
        out.write("\n")
    os.replace(out.name, path)


def label_csv(path, labels):
    mode = stat.S_IMODE(path.stat().st_mode)
    with path.open(newline="") as src:
        reader = csv.DictReader(src)
        if not reader.fieldnames:
            raise ValueError(f"Missing CSV header in {path.name}")
        fields = list(dict.fromkeys([*reader.fieldnames, *labels]))
        with tempfile.NamedTemporaryFile("w", newline="", dir=path.parent, delete=False) as out:
            writer = csv.DictWriter(out, fields)
            writer.writeheader()
            for row in reader:
                if any(row.get(k) not in (None, "", v) for k, v in labels.items()):
                    raise ValueError("This result already belongs to another prompt revision")
                writer.writerow(dict(row, **labels))
    os.chmod(out.name, mode)
    os.replace(out.name, path)
