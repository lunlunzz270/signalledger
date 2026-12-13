"""Write a dataset for hosted pages and a matching snapshot for local file previews."""

import json
from pathlib import Path


def write_snapshot(path: Path, data):
    payload = json.dumps(data, allow_nan=False, separators=(",", ":"))
    script = (
        "window.signalLedgerSnapshots ??= {};\n"
        f"window.signalLedgerSnapshots[{json.dumps(path.stem)}] = {payload};\n"
    )
    replace_text(path.with_suffix(".js"), script)


def write_dataset(path: Path, data):
    payload = json.dumps(data, indent=2, allow_nan=False) + "\n"
    write_snapshot(path, data)
    replace_text(path, payload)


def replace_text(path: Path, text: str):
    pending = path.with_name(path.name + ".tmp")
    pending.write_text(text, encoding="utf-8")
    pending.replace(path)
