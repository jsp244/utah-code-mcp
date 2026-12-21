"""Load Title 52 into a scratch database, then an edited copy, and check what the update records.
Needs a scratch database:  runuser -u postgres -- psql -c "create database utcode_test owner utcode encoding 'UTF8' locale 'C.UTF-8' template template0"
                           runuser -u postgres -- psql -d utcode_test -c "create extension vector; create extension pg_trgm"
Run:  runuser -u utcode -- /opt/utcode/venv/bin/python /opt/utcode/tests/change_test.py      (then drop the database)
"""
import os, re, sys
os.environ["UTCODE_DSN"] = "dbname=utcode_test"
APP = os.environ.get("UTCODE_APP", "/opt/utcode")
sys.path.insert(0, APP)
import load, parse, psycopg  # noqa: E402
conn = psycopg.connect("dbname=utcode_test"); conn.execute(open(APP + "/schema.sql").read()); conn.commit(); cur = conn.cursor()
url = next(u for c, n, u in load.source_list({"52"}) if n == "52")
x = load.get(url)[1].decode("utf-8")
def put(data):
    n, name, secs = parse.parse(data.encode(), "code"); first = not cur.execute("select 1 from section limit 1").fetchone()
    got = load.store(cur, "code", n, secs, first); conn.commit(); return got
put(x)
y = x.replace("not less than 24 hours' public notice of each meeting.", "not less than 48 hours' public notice of each meeting.", 1)
y = re.sub(r'<section number="52-4-210">.*?</section>', "", y, count=1, flags=re.S)
y = y.replace('<section number="52-4-209">', '<section number="52-4-209.5"><histories><history>Enacted by Chapter <modchap sess="2027GS">9</modchap>, 2027 General Session</history><modyear>2027</modyear></histories><catchline>Test section.</catchline><tab/>New text.</section><section number="52-4-209">', 1)
y = y.replace('<section number="52-4-101">', '<section number="52-4-101"><effdate>7/1/2027</effdate>', 1)
got = {c[1:3] for c in put(y)}
want = {("52-4-101", "dates changed"), ("52-4-202", "text changed"), ("52-4-209.5", "added"), ("52-4-210", "removed")}
print("changes recorded:", sorted(got))
kept = cur.execute("select count(*) from section where cite='52-4-202' and not is_current and body like '%24 hours%'").fetchone()[0]
again = put(y)
ok = got == want and kept == 1 and again == []
print("old text kept:", kept == 1, "| second run records nothing:", again == [])
print("PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
