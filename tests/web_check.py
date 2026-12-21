"""Compare 25 random sections with the public section pages on le.utah.gov (a different file from the XML that is loaded).
Run:  runuser -u utcode -- /opt/utcode/venv/bin/python /opt/utcode/tests/web_check.py [seed]"""
import html, os, random, re, sys
sys.path.insert(0, os.environ.get("UTCODE_APP", "/opt/utcode"))
import load, psycopg  # noqa: E402
c = psycopg.connect(os.environ.get("UTCODE_DSN", "dbname=utcode")); random.seed(int(sys.argv[1]) if len(sys.argv) > 1 else 7)
rows = c.execute("select cite, url, catchline, body, eff_date from section where is_current and corpus='code' and eff_date is null and end_date is null order by id").fetchall()
norm = lambda s: re.sub(r"[^0-9a-z]", "", s.lower())
ok = bad = 0
for cite, url, catch, body, eff in random.sample(rows, 25):
    st, b, _ = load.get(url); t = b.decode("utf-8", "replace")
    m = re.search(r"(C[0-9A-Za-z.\-]+_[0-9]+)\.html", t)
    if st != 200 or not m: print("?", cite, st, url); bad += 1; continue
    st, b, _ = load.get(url.rsplit("/", 1)[0] + "/" + m.group(1) + ".html"); x = b.decode("utf-8", "replace")
    page = norm(html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?s)<(script|style).*?</\1>", " ", x))))
    ours = norm(body)
    good = ours in page and norm(catch) in page
    ok += good; bad += not good
    if not good:
        i = next((k for k in range(0, len(ours), 40) if ours[k:k+40] not in page), 0); print("DIFF", cite, len(ours), url, "| ours:", ours[i:i+60])
print("match", ok, "problem", bad)
