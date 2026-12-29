"""Load Title 52 into a scratch database, then an edited copy, and check what the update records. Then check that robots.txt is obeyed,
and that a missing or short list, or a law page that cannot be read, is reported as a failure and removes nothing.
Reads 3 pages from le.utah.gov, 10 seconds apart, and 3 from its data service.
Needs a scratch database:  runuser -u postgres -- psql -c "create database utcode_test owner utcode encoding 'UTF8' locale 'C.UTF-8' template template0"
                           runuser -u postgres -- psql -d utcode_test -c "create extension vector; create extension pg_trgm"
Run:  runuser -u utcode -- /opt/utcode/venv/bin/python /opt/utcode/tests/change_test.py      (then drop the database)
"""
import http.client, io, json, os, re, sys, time, urllib.error, urllib.request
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
def pretend(rules, fn, page=lambda url: b"a page", known={}):
    """(addresses asked for, waits, result or error) of fn() when every site has this robots.txt and answers with page(url).
    An answer of None = it cannot be read, a number = that HTTP status, an exception = the transfer ends with it. known = the rules kept from before."""
    asked, waits = [], []
    def site(req, **k):
        asked.append(req.full_url)
        body = rules if req.full_url.endswith("/robots.txt") else page(req.full_url)
        if body is None: raise OSError("the site is down")
        if isinstance(body, int): raise urllib.error.HTTPError(req.full_url, body, "Pretend", {}, None)
        if isinstance(body, Exception): raise body
        return Page(body)
    load._robots.clear(); load._last.clear(); load._known.clear(); load._known.update(known)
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
X = "https://x.example"
def tried(u):
    try: return load.get(u)[0]
    except RuntimeError as e: return str(e)
for a in (400, 401, 403, 404, 410, 451):
    asked, waits, out = pretend(a, lambda: [tried(X + "/one"), tried(X + "/two")])
    check(f"robots.txt answers {a}: there are no rules, and it is asked once", out == [200, 200] and asked == [X + "/robots.txt", X + "/one", X + "/two"], out)
for a in (429, 500, 503, None):
    asked, waits, out = pretend(a, lambda: [tried(X + "/one"), tried(X + "/two")])
    check(f"robots.txt answers {a or 'nothing'}: the site is closed for this run", all("x.example is closed for this run" in t for t in map(str, out)) and asked == [X + "/robots.txt"] * 4, out)
def before(h): return {"x.example": [time.time() - h * 3600, "User-agent: *\nCrawl-delay: 7\nDisallow: /shut/\n"]}  # rules read h hours ago
asked, waits, out = pretend(503, lambda: [tried(X + p) for p in ("/one", "/shut/two", "/three")], known=before(24.4))
check("the next night it cannot be read: the rules of the night before count, with their pause",
      out[::2] == [200, 200] and "closes this page" in str(out[1]) and asked == [X + p for p in ("/robots.txt", "/one", "/three")] and [round(w) for w in waits] == [7, 7], out, waits)
asked, waits, out = pretend(503, lambda: tried(X + "/one"), known=before(48.4))
check("... not those of two nights before", "closed for this run" in str(out) and set(asked) == {X + "/robots.txt"}, out)
asked, waits, out = pretend(b"User-agent: *\nDisallow: /xcode/\n", lambda: load.update(conn))
check("a closed list of titles is reported as a failure", out == ([], ["robots.txt closes this page to programs: " + load.INDEX]))

# Last the whole nightly command, in an empty database, on a pretend Legislature: 96 titles, 23 articles and 17 rule titles with one section
# each, a new law that renumbered one of them, and an old law whose bill is not online.
cur.execute("truncate source, section, change, law, law_scan, renumber cascade"); conn.commit(); load.embedder.URL = ""
NEW, GLEN, TOKEN = f"{time.localtime().tm_year}GS", load.GLEN, load.TOKEN
CONST, RULES, LAWS = f"{GLEN}/const/list/{TOKEN}", f"{GLEN}/rule/list/{TOKEN}", LE + "/asp/passedbills/passedbills.asp?Session="
BILL = f"{LE}/Session/{NEW[:4]}/bills/enrolled/HB0001.xml"
def file(tag, number, section):
    return (f'<{tag} number="{number}"><catchline>Name</catchline><section number="{section}"><histories><history>Amended by Chapter 174, 1997 General Session</history><history>'
            f'Renumbered and Amended by Chapter 5, {NEW[:4]} General Session</history></histories><catchline>Heading</catchline>Text.</section></{tag}>').encode()
def law(chapter, bill): return f'<TR id="rowheader"><TD>Recodification</TD><TD><A HREF="x">{bill}</A></TD><TD>{chapter}</TD></TR>'.encode()
titles = [str(n) for n in range(1, 97)]
articles = {"Preamble": 0, **{"Article " + r: load.roman(r) for r in "I II III IV V VI VII VIII IX X XI XII XIII XIV XV XVI XVII XVIII XX XXII XXIII XXIV".split()}}
houses = [f"{h}{n}" for h, last in (("HR", 5), ("JR", 7), ("SR", 5)) for n in range(1, last + 1)]
SITE = {load.INDEX: "".join(f"Title{t}/{t}.html?v=C{t}_1 " for t in titles).encode(), CONST: "".join(f'<article number="{a}"/>' for a in articles).encode(),
        RULES: "".join(f'<title number="{r}"/>' for r in houses).encode(), LAWS + NEW: law(5, "HB0001"), LAWS + "1997GS": law(174, "HB0143"),
        BILL: b'<bsec num="5-1-1" newnum="5-1-101">'.ljust(2000),
        **{f"{LE}/xcode/Title{t}/C{t}_1.xml": file("title", t, t + "-1-101") for t in titles},
        **{f"{GLEN}/const/A{n}/{TOKEN}": file("article", a, a + ", Section 1") for a, n in articles.items()},
        **{f"{GLEN}/rule/{r}/{TOKEN}": file("title", r, r + "-1-101") for r in houses}}
def night(changed={}, rules=closed):
    """(exit code, last line of the log, priorities of the alerts, their text) when these pages of the pretend site answer differently."""
    lines, alerts = [], []
    def command():
        try: load.main()
        except SystemExit as e: return e.code
        except Exception as e: return "it died: " + repr(e)
    with mock.patch("sys.argv", ["load.py", "update"]), mock.patch.object(load, "log", lambda *a: lines.append(" ".join(map(str, a)))), \
         mock.patch.object(load, "notify", lambda title, body, prio="default", tags="": alerts.append((prio, body))):
        code = pretend(rules, command, lambda url: {**SITE, **changed}.get(url, 404))[2]
    return code, lines[-1], [p for p, _ in alerts], " | ".join(b.split("\n")[0] for _, b in alerts)
def rows(sql): conn.rollback(); return cur.execute(sql).fetchall()
def stored(): return rows("select f.corpus, count(distinct number), count(*) from source f join section s on s.corpus=f.corpus and title_num=number and is_current group by 1 order by 1")
def reported(out, text): return out[:3] == (1, "0 changes, 1 failures", ["high"]) and text in out[3]
fine, whole, moved = (None, "0 changes, 0 failures", [], ""), [("code", 96, 96), ("constitution", 23, 23), ("rules", 17, 17)], [("5-1-1", "5-1-101")]
out = night()
check("a complete site is stored without a failure", out == fine and stored() == whole and rows("select old_cite, new_cite from renumber") == moved, out[1], stored())
check("an old bill that is not online is no failure", rows("select session, status from law_scan order by 1") == [("1997GS", "enrolled bill not online"), (NEW, "ok")])
def later(h):
    """h hours go by. Returns the sites whose rules are kept."""
    conn.rollback(); kept = json.loads(load.get_meta(conn, "robots") or "{}")
    load.set_meta(conn, "robots", json.dumps({k: [t - h * 3600, x] for k, (t, x) in kept.items()})); conn.commit(); return sorted(kept)
check("the rules of both sites are kept for the next night", later(24.4) == ["glen.le.utah.gov", "le.utah.gov"])
out = night(rules=503)
check("a night on which no robots.txt can be read: the update runs by the rules of the night before", out == fine and stored() == whole, out)
later(24.4); out = night(rules=503)
check("the second such night: nothing is asked for, it is reported, and nothing is removed", out[0] == 1 and out[2] == ["high"] and "closed for this run" in out[3] and stored() == whole, out)
out = night()
check("the night after everything is as before", out == fine and stored() == whole, out)
for name, page in (("titles", load.INDEX), ("articles", CONST), ("rule titles", RULES)):
    for how, answer, text in (("missing", 404, "looks wrong: only 0"), ("empty", b"", "looks wrong: only 0"), ("half", SITE[page][:len(SITE[page]) // 2], "looks wrong: only"),
                              ("unreadable", None, "cannot read " + page), ("broken off", http.client.IncompleteRead(b""), "cannot read " + page)):
        out = night({page: answer})
        check(f"list of {name} {how}: reported, and nothing is removed", reported(out, text) and stored() == whole, out[3] or out)
for name, page, folder in (("passed-bills list", LAWS + NEW, b"/asp/"), ("new enrolled bill", BILL, b"/Session/")):
    for how, changed, robots in (("unreadable", {page: None}, closed), ("closed", {}, b"User-agent: *\nDisallow: " + folder), ("missing", {page: 404}, closed), ("empty", {page: b""}, closed)):
        cur.execute("delete from law_scan"); cur.execute("delete from renumber"); conn.commit()
        out = night(changed, robots)
        check(f"{name} {how}: reported", reported(out, NEW), out[3] or out)
out = night()
check("a bill that could not be read is read the next night", out == fine and rows("select old_cite, new_cite from renumber") == moved, out[3] or out[1])
out = night({CONST: SITE[CONST].replace(b'<article number="Article XVIII"/>', b"")})
check("a single repealed article is still removed", out == (None, "1 changes, 0 failures", ["default"], "1 removed") and stored() == [whole[0], ("constitution", 22, 22), whole[2]], out[3], stored())
print("PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
