"""Read FRED graph downloads without an API key."""
import csv
import io
from urllib.parse import urlencode
from urllib.request import urlopen
from zipfile import ZipFile, is_zipfile


def download_fred(series, start, end):
    query = urlencode({"id": ",".join(series), "cosd": start, "coed": end})
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?{query}"
    with urlopen(url, timeout=35) as response:
        return response.read()


def fred_rows(payload):
    # The graph service returns frequency groups as independent CSVs in a ZIP.
    archive = io.BytesIO(payload)
    if is_zipfile(archive):
        with ZipFile(archive) as files:
            tables = [files.read(name) for name in files.namelist() if name.endswith(".csv")]
    else:
        tables = [payload]
    for table in tables:
        yield from csv.DictReader(io.StringIO(table.decode("utf-8-sig")))
