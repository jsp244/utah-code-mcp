"""Is every source in the register, data/sources.csv, and does the page SOURCES.md say the same?

Run in the repository:  python tests/sources_test.py        (needs no database, no network and no packages)

A new table that takes facts from outside, or a new address in the loader, needs a line in both files. A table that is made from the others
belongs into MADE below.
"""
import csv
import os
import re
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
COLUMNS = "id name publisher address feeds program how often run original back limits".split()
MADE = {"chunk", "change", "lex", "meta"}  # search pieces, differences the nightly update noticed, word counts, settings
bad = 0


def read(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
        return f.read()


def check(ok, what, *more):
    global bad
    bad += not ok
    print(("ok    " if ok else "WRONG ") + what, *([] if ok else more))


if not os.path.exists(os.path.join(ROOT, "data", "sources.csv")):
    sys.exit("Run this in the repository: the register, data/sources.csv, is not installed with the program.")
rows, page, loader = list(csv.DictReader(read("data", "sources.csv").splitlines())), read("SOURCES.md"), read("app", "load.py")
where = " ".join(r["address"] for r in rows)
tables = set(re.findall(r"(?m)^CREATE TABLE IF NOT EXISTS (\w+)", read("app", "schema.sql")))
fed = {t for r in rows for t in r["feeds"].split()}

check(list(rows[0]) == COLUMNS and len({r["id"] for r in rows}) == len(rows), "the register has its columns, and no name twice")
empty = [(r["id"], c) for r in rows for c in COLUMNS if not r[c]]
check(not empty, "every line says where the source is, how it is read, where a copy lies and how a record leads back", empty)
check(fed | MADE == tables and not fed & MADE, "every table has a source, or is made from the others", tables - fed - MADE, (fed | MADE) - tables, fed & MADE)
gone = [f for r in rows for f in r["program"].split() if not os.path.exists(os.path.join(ROOT, "app", f))]
check(not gone, "every program named there exists", gone)

# Every address that the loader opens: {GLEN} is a constant, any other {...} stands for something that changes.
constants = dict(re.findall(r'(?m)^([A-Z]+) = "(https://[^"]+)"', loader))
opened = set(constants.values()) | set(re.findall(r'f"((?:https://|\{[A-Z]+\}/)[^"]+)"', loader))
opened = {re.sub(r"\{([A-Z]+)\}", lambda m: constants.get(m[1], m[0]), u) for u in opened if not u.endswith("/robots.txt")}
lost = [u for u in opened if not re.search(r"[^\s;,)]+".join(re.escape(x) for x in re.split(r"\{[^{}]*\}", u)), where)]
check(len(opened) >= 11 and not lost, "every address that the loader opens is in the register", lost or sorted(opened))

# The page and the register say the same.
lost = [r["id"] for r in rows if f"`{r['id']}`" not in page] + [u for u in re.findall(r"https?://[^\s;,)]+", where) if u not in page]
check(not lost, "every source and every address of the register is on the page", lost)
back, last = (page.split(f"\n## {h}\n")[1].split("\n## ")[0] for h in ("From a record back to its source", "Last check"))
check(all(f"`{t}`" in back for t in tables), "the page says for every table how a record leads back", [t for t in tables if f"`{t}`" not in back])
check(re.match(r"\s*\*\*[A-Z][a-z]+ \d+, 20\d\d\.\*\*", last) and all(f"| `{t}` |" in last for t in fed), "the last check has a date and a count for every table with facts",
      [t for t in fed if f"| `{t}` |" not in last])

# Nothing private: no names or addresses of a home network, and TOKEN in place of a token.
private = re.findall(r"\S*\.lan\b\S*|\b(?:192\.168|10\.\d+|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+\b|glen\.le\.utah\.gov/(?!\S*TOKEN|robots\.txt)[\w/]+", page + " ".join(v for r in rows for v in r.values()))
check(not private, "nothing private is in the two files", private)

print("PASS" if not bad else f"FAIL: {bad} wrong")
sys.exit(bool(bad))
