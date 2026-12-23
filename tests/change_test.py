"""Load Title 52 into a scratch database, then an edited copy, and check what the update records. Then check that robots.txt is obeyed.
Reads 3 pages from le.utah.gov, 10 seconds apart, and 3 from its data service.
Needs a scratch database:  runuser -u postgres -- psql -c "create database utcode_test owner utcode encoding 'UTF8' locale 'C.UTF-8' template template0"
                           runuser -u postgres -- psql -d utcode_test -c "create extension vector; create extension pg_trgm"
Run:  runuser -u utcode -- /opt/utcode/venv/bin/python /opt/utcode/tests/change_test.py      (then drop the database)
"""
import io, os, re, sys, time, urllib.request
from unittest import mock
os.environ["UTCODE_DSN"] = "dbname=utcode_test"
APP = os.environ.get("UTCODE_APP", "/opt/utcode")
sys.path.insert(0, APP)
import load, parse, psycopg  # noqa: E402
real, sent = urllib.request.urlopen, []
def noted(req, **k):  # every request to the real sites, with the time it was sent
    sent.append((req.full_url, time.time())); return real(req, **k)
urllib.request.urlopen = noted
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

# robots.txt. First the requests above, on the real site: its rules come first, and it asks for 10 seconds between two requests.
LE = "https://le.utah.gov"
def check(name, good, *more):
    global ok
    ok = ok and good; print(name + ":", good, *more)
le = [(u, t) for u, t in sent if u.startswith(LE + "/")]
gaps = [round(b[1] - a[1], 2) for a, b in zip(le, le[1:])]
check("robots.txt read first, then 10 seconds between requests", le[0][0] == LE + "/robots.txt" and len(gaps) == 2 and min(gaps) >= 10, gaps)

# Then a pretend site (no request leaves this machine, and nobody waits).
class Page(io.BytesIO):
    status, headers = 200, {}
def pretend(rules, fn):
    """(addresses asked for, waits, result or error) of fn() when every site has this robots.txt; None = it cannot be read."""
    asked, waits = [], []
    def site(req, **k):
        asked.append(req.full_url)
        if not req.full_url.endswith("/robots.txt"): return Page(b"a page")
        if rules is None: raise OSError("the site is down")
        return Page(rules)
    load._robots.clear(); load._last.clear()
    with mock.patch("urllib.request.urlopen", site), mock.patch("time.sleep", waits.append):
        try: return asked, waits, fn()
        except RuntimeError as e: return asked, waits, str(e)
closed, floor = b"User-agent: *\nCrawl-delay: 10\nDisallow: /DynaBill/svotes.jsp\n", LE + "/DynaBill/svotes.jsp?sessionid=2026GS&voteid=1011&house=H"
asked, waits, out = pretend(closed, lambda: [load.get(u) for u in (LE + "/one", LE + "/two", load.GLEN + "/three", floor)])
check("a closed page is refused without asking for it", out == "robots.txt closes this page to programs: " + floor and floor not in asked, out)
check("robots.txt is read once per host", asked == [LE + "/robots.txt", LE + "/one", LE + "/two", load.GLEN + "/robots.txt", load.GLEN + "/three"])
asked, waits, out = pretend(closed.replace(b"10", b"25"), lambda: [load.get(LE + "/one"), load.get(LE + "/two")])
check("a longer wait is kept when the site asks for one", len(waits) == 2 and min(waits) > 24, [round(w, 1) for w in waits])
asked, waits, out = pretend(None, lambda: load.get(LE + "/one"))
check("nothing is read while robots.txt cannot be", set(asked) == {LE + "/robots.txt"}, out)
asked, waits, out = pretend(b"User-agent: *\nDisallow: /xcode/\n", lambda: load.update(conn))
check("a closed list of titles is reported as a failure", out == ([], ["robots.txt closes this page to programs: " + load.INDEX]))
print("PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
