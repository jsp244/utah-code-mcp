"""Keep the utcode database in step with le.utah.gov.

  load.py init                 create the tables (safe to run again)
  load.py update               fetch changed files, store the differences, embed new text, read new renumberings
                               (the first run loads everything; --titles 52,63G limits a trial load to some titles)
  load.py laws                 load the passed-bills lists (session law chapter -> bill)
  load.py renumber             read the enrolled bills for old -> new section numbers
  load.py embed                embed whatever has no embedding yet
  load.py reembed              start over with the model in UTCODE_EMBED_MODEL (after changing models)
  load.py words                recount the words for keyword search
  load.py stats

Settings come from the environment (see utcode.env.example): UTCODE_DSN, UTCODE_EMBED_*, UTCODE_NOTIFY_*.
"""
import argparse
import collections
import hashlib
import html
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

import psycopg

import embedder
import parse
from robots import Rules

DSN = os.environ.get("UTCODE_DSN", "dbname=utcode")
# Seconds between two requests to one host; a longer wait in the host's robots.txt wins. le.utah.gov asks for 10 there (and answers
# bursts with "Request Rejected"); glen, its data service for programs, has no such file.
PAUSE = collections.defaultdict(lambda: 2, {"le.utah.gov": 10})
UA = {"User-Agent": "Mozilla/5.0"}
# The list page of the current code. (Not xcode/C_1800010118000101.xml: that single-file copy dates from 2014.)
INDEX = "https://le.utah.gov/xcode/C_1800010118000101.html"
GLEN = "https://glen.le.utah.gov"
# The Legislature's developer page uses this public token; ask them for your own if you call often.
TOKEN = os.environ.get("UTCODE_LE_TOKEN", "1234")
# Alerts after an update: an ntfy-style URL (POST, Title/Priority/Tags headers) and/or a folder that a relay forwards
# (one file per alert: topic, priority, tags, title, then the body).
NOTIFY_URL = os.environ.get("UTCODE_NOTIFY_URL", "").strip()
NOTIFY_DIR = os.environ.get("UTCODE_NOTIFY_DIR", "").strip()
NOTIFY_TOPIC = os.environ.get("UTCODE_NOTIFY_TOPIC", "utcode")
ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}
_last, _robots = collections.defaultdict(float), {}  # when a host's last answer ended; its rules in this run, None if they cannot be read
_known = {}  # [time, text] of the last robots.txt of each host (kept in table meta)


def log(*a):
    print(*a, flush=True)


def robots(host):
    """The rules in a host's robots.txt, read once per run. An answer 4xx means that there are none (RFC 9309, 2.3.1.3). When the file cannot be
    read (no answer, 429, 5xx), the answer of the night before counts; without one, nothing on that host is open in this run."""
    if host not in _robots:
        at, text = _known.get(host, (0, None))
        if time.time() - at > 36 * 3600:
            text = None
        try:
            st, body, _ = get(f"https://{host}/robots.txt", tries=4 if text is None else 1)
            text, said = (body.decode("utf-8", "replace"), "robots.txt read") if st == 200 else ("", "no robots.txt")
            _known[host] = [time.time(), text]
        except RuntimeError as e:
            log(f"  {e}")
            said = "closed for this run" if text is None else f"the rules of {datetime.fromtimestamp(at):%m/%d %H:%M} still count"
        _robots[host] = None if text is None else Rules(text)
        PAUSE[host] = max(PAUSE[host], _robots[host].pause if _robots[host] else 0)
        log(f"{host}: {said}" + (f", {PAUSE[host]:g} s between requests" if _robots[host] else ""))
    if not _robots[host]:
        raise RuntimeError(f"{host} is closed for this run, its robots.txt cannot be read")
    return _robots[host]


def is_open(url):
    """False for a page that the site closes to programs."""
    return url.endswith("/robots.txt") or robots(url.split("/")[2]).allows(url)


def get(url, headers=None, tries=4):
    """(status, body, headers); 304 and 404 are returned, other failures are retried. Never asks for a page that is closed to programs."""
    if not is_open(url):
        raise RuntimeError(f"robots.txt closes this page to programs: {url}")
    host = url.split("/")[2]
    for i in range(tries):
        wait = PAUSE[host] - (time.time() - _last[host])
        if wait > 0:
            time.sleep(wait)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={**UA, **(headers or {})}), timeout=120) as r:
                body = r.read()
                if b"Request Rejected" in body[:400]:
                    raise OSError("Request Rejected")
                return r.status, body, r.headers
        except urllib.error.HTTPError as e:
            if e.code in (304, 404) or url.endswith("/robots.txt") and 400 <= e.code < 500 and e.code != 429:
                return e.code, b"", e.headers
            err = e
        except (OSError, http.client.HTTPException) as e:  # the second when an answer breaks off halfway
            err = e
        finally:
            _last[host] = time.time()  # the wait counts from the end of the answer
        if i + 1 < tries:
            log("  retry", i + 1, url, err)
            time.sleep(20 * (i + 1))
    raise RuntimeError(f"cannot read {url}: {err}")


def notify(title, body, prio="default", tags="scroll"):
    if NOTIFY_URL:
        try:
            req = urllib.request.Request(NOTIFY_URL, body.encode(), {"Title": title.encode("ascii", "replace").decode(), "Priority": prio, "Tags": tags})
            urllib.request.urlopen(req, timeout=30).read()
        except OSError as e:
            log("notify failed:", e)
    if NOTIFY_DIR:
        try:
            os.makedirs(NOTIFY_DIR, exist_ok=True)
            f = f"{NOTIFY_DIR}/{int(time.time())}.{os.getpid()}.{len(body)}"
            with open(f + ".tmp", "w") as h:
                h.write("\n".join([NOTIFY_TOPIC, prio, tags, title, body]) + "\n")
            os.rename(f + ".tmp", f + ".msg")
        except OSError as e:
            log("notify failed:", e)


# ---------------------------------------------------------------- sources

def roman(s):
    n = 0
    for a, b in zip(s, s[1:] + " "):
        v = ROMAN[a]
        n += -v if ROMAN.get(b, 0) > v else v
    return n


def source_list(only=None):
    """[(corpus, number, url)] of everything the Legislature publishes now (only: limit to these title numbers).
    update() takes a file that is not listed for repealed, so a list that is far too short is an error
    (December 2026: 96 titles, 23 articles with the preamble, 17 rule titles)."""
    out = []
    _, b, _ = get(INDEX)
    for t, v in sorted(set(re.findall(r"Title([0-9A-Z]+)/[0-9A-Z]+\.html\?v=(C[0-9A-Z]+_[0-9]+)", b.decode("utf-8", "replace")))):
        out.append(("code", t, f"https://le.utah.gov/xcode/Title{t}/{v}.xml"))
    if len(out) < 80:
        raise RuntimeError(f"title list looks wrong: only {len(out)} titles")
    _, b, _ = get(f"{GLEN}/const/list/{TOKEN}")
    found = re.findall(r'<article number="([^"]+)"', b.decode("latin-1"))
    if len(found) < 20:
        raise RuntimeError(f"Constitution list looks wrong: only {len(found)} articles")
    for n in found:
        m = re.fullmatch(r"Article ([IVXLC]+)", n)
        out.append(("constitution", n, f"{GLEN}/const/A{roman(m.group(1)) if m else 0}/{TOKEN}"))  # A0 = the preamble
    _, b, _ = get(f"{GLEN}/rule/list/{TOKEN}")
    found = re.findall(r'<title number="([^"]+)"', b.decode("latin-1"))
    if len(found) < 14:
        raise RuntimeError(f"rules list looks wrong: only {len(found)} titles")
    for n in found:
        out.append(("rules", n, f"{GLEN}/rule/{n}/{TOKEN}"))
    if only:
        out = [x for x in out if x[0] == "code" and x[1].upper() in only]
    return out


# ---------------------------------------------------------------- storing

COLS = ("corpus cite title_num title_name chapter_num chapter_name part_num part_name catchline body labels history note "
        "eff_date end_date end_type sort_pos hash url").split()


def key(cite, h, eff, end, etype):
    return (cite, h, eff, end, etype)


def store(cur, corpus, number, secs, first):
    """Write the differences between the database and a freshly parsed file. Returns the change list."""
    cur.execute("SELECT id, cite, hash, eff_date, end_date, end_type, catchline, body, sort_pos, title_name, chapter_name, part_name "
                "FROM section WHERE corpus=%s AND title_num=%s AND is_current", (corpus, number))
    old, by_cite = collections.defaultdict(list), collections.defaultdict(list)
    for r in cur.fetchall():
        old[key(*r[1:6])].append(r)
        by_cite[r[1]].append(r)
    new_ids, touched, now_cites = {}, set(), collections.defaultdict(list)
    for s in secs:
        s["title_num"] = number
        now_cites[s["cite"]].append(s)
        k = key(s["cite"], s["hash"], s["eff_date"], s["end_date"], s["end_type"])
        if old.get(k):
            r = old[k].pop()
            if (r[8], r[9], r[10], r[11]) != (s["sort_pos"], s["title_name"], s["chapter_name"], s["part_name"]):
                cur.execute("UPDATE section SET sort_pos=%s, title_name=%s, chapter_name=%s, part_name=%s, chapter_num=%s, part_num=%s, url=%s WHERE id=%s",
                            (s["sort_pos"], s["title_name"], s["chapter_name"], s["part_name"], s["chapter_num"], s["part_num"], s["url"], r[0]))
            continue
        touched.add(s["cite"])
        s["labels"] = [r[0] for r in s["rows"]]
        cur.execute(f"INSERT INTO section ({','.join(COLS)}) VALUES ({','.join(['%s'] * len(COLS))}) RETURNING id", [s[c] for c in COLS])
        sid = cur.fetchone()[0]
        new_ids.setdefault(s["cite"], sid)
        cur.executemany("INSERT INTO chunk (section_id, seq, label, body) VALUES (%s,%s,%s,%s)",
                        [(sid, i, a, b) for i, (a, b) in enumerate(parse.chunks(s))])
        if s["xrefs"]:
            cur.executemany("INSERT INTO xref (section_id, from_label, to_ref, to_cite) VALUES (%s,%s,%s,%s)",
                            [(sid, a, b, c) for a, b, c in dict.fromkeys(s["xrefs"])])
    gone = [r for rows in old.values() for r in rows]
    for r in gone:
        touched.add(r[1])
        cur.execute("UPDATE section SET is_current=false, removed_at=now() WHERE id=%s", (r[0],))
        cur.execute("DELETE FROM chunk WHERE section_id=%s", (r[0],))
    changes = []
    if not first:
        for c in sorted(touched):
            was, now = by_cite.get(c, []), now_cites.get(c, [])
            if not was:
                kind = "added"
            elif not now:
                kind = "removed"
            elif {(r[6], r[7]) for r in was} == {(s["catchline"], s["body"]) for s in now}:
                kind = "dates changed"
            else:
                kind = "text changed"
            catch = (now[0]["catchline"] if now else was[0][6])
            lost = [r[0] for r in gone if r[1] == c]
            cur.execute("INSERT INTO change (corpus, cite, kind, catchline, old_id, new_id) VALUES (%s,%s,%s,%s,%s,%s)",
                        (corpus, c, kind, catch, lost[0] if lost else None, new_ids.get(c)))
            changes.append((corpus, c, kind, catch))
    return changes


def update(conn, seed=None, only=None):
    cur = conn.cursor()
    try:
        srcs = source_list(only)
    except RuntimeError as e:  # no list (the site is down, or closed it to programs): keep the copy we have and report it
        log("FAILED", e)
        return [], [str(e)]
    log(len(srcs), "files listed")
    cur.execute("SELECT corpus, number, last_modified, sha256 FROM source")
    known = {(a, b): (c, d) for a, b, c, d in cur.fetchall()}
    meta = json.load(open(f"{seed}/meta.json")) if seed else {}
    changes, failed = [], []
    for corpus, num, url in srcs:
        lm, sha = known.get((corpus, num), (None, None))
        try:
            if seed and corpus == "code" and num in meta and not sha:
                st, data, new_lm = 200, open(f"{seed}/{num}.xml", "rb").read(), meta[num]["last_modified"]
            else:
                st, data, h = get(url, {"If-Modified-Since": lm} if lm and sha else None)
                new_lm = h.get("Last-Modified") if st == 200 else lm
            if st == 404:
                raise RuntimeError("404")
            nsha = hashlib.sha256(data).hexdigest() if st == 200 else sha
            if nsha == sha:
                cur.execute("UPDATE source SET checked_at=now(), last_modified=%s WHERE corpus=%s AND number=%s", (new_lm, corpus, num))
                conn.commit()
                continue
            pnum, name, secs = parse.parse(data, corpus)
            if pnum != num:
                raise RuntimeError(f"file says it is {pnum!r}, expected {num!r}")
            got = store(cur, corpus, num, secs, first=sha is None)
            cur.execute("INSERT INTO source (corpus, number, name, url, last_modified, sha256, sections, checked_at, loaded_at) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,now(),now()) ON CONFLICT (corpus, number) DO UPDATE SET name=excluded.name, url=excluded.url, "
                        "last_modified=excluded.last_modified, sha256=excluded.sha256, sections=excluded.sections, checked_at=now(), loaded_at=now()",
                        (corpus, num, name, url, new_lm, nsha, len(secs)))
            conn.commit()
            changes += got
            log(f"{corpus} {num}: {len(secs)} sections, {len(got)} changes")
        except Exception as e:  # one bad file must not stop the others
            conn.rollback()
            failed.append(f"{corpus} {num}: {e}")
            log("FAILED", failed[-1])
    # A title that vanished from the list was repealed or moved.
    listed = {(a, b) for a, b, _ in srcs}
    for corpus, num in (set() if only else set(known) - listed):
        got = store(cur, corpus, num, [], first=False)
        cur.execute("DELETE FROM source WHERE corpus=%s AND number=%s", (corpus, num))
        conn.commit()
        changes += got
        log(f"{corpus} {num}: no longer published, {len(got)} sections removed")
    return changes, failed


# ---------------------------------------------------------------- embeddings

def get_meta(conn, k):
    r = conn.execute("SELECT value FROM meta WHERE key=%s", (k,)).fetchone()
    return r[0] if r else None


def set_meta(conn, k, v):
    conn.execute("INSERT INTO meta VALUES (%s,%s) ON CONFLICT (key) DO UPDATE SET value=excluded.value", (k, v))


def embed_missing(conn, batch=32):
    if not embedder.enabled():
        log("embeddings off (UTCODE_EMBED_URL is empty)")
        return 0
    have = get_meta(conn, "embed_model")
    if have and have != embedder.MODEL:
        raise RuntimeError(f"the stored embeddings come from {have}, UTCODE_EMBED_MODEL is {embedder.MODEL}: run load.py reembed")
    if not have:
        set_meta(conn, "embed_model", embedder.MODEL)
        conn.commit()
    cur, n, t = conn.cursor(), 0, time.time()
    while True:
        cur.execute("SELECT c.id, c.body, s.cite, s.catchline, s.title_name, s.chapter_name, s.part_name FROM chunk c JOIN section s ON s.id=c.section_id "
                    "WHERE c.embedding IS NULL ORDER BY c.id LIMIT %s", (batch,))
        rows = cur.fetchall()
        if not rows:
            break
        vecs = embedder.embed([embedder.document(r[2], r[3], " > ".join(x for x in r[4:7] if x), r[1]) for r in rows])
        cur.executemany("UPDATE chunk SET embedding=%s::vector WHERE id=%s", [(json.dumps(v), r[0]) for v, r in zip(vecs, rows)])
        conn.commit()
        n += len(rows)
        if n % (batch * 100) == 0:
            log(f"  embedded {n} in {time.time() - t:.0f} s")
    log(f"embedded {n} pieces in {time.time() - t:.0f} s")
    return n


def reembed(conn):
    """Throw away every embedding and make them again with the configured model (and size)."""
    dim = conn.execute("SELECT atttypmod FROM pg_attribute WHERE attrelid='chunk'::regclass AND attname='embedding'").fetchone()[0]
    conn.execute("DROP INDEX IF EXISTS chunk_vec")
    conn.execute("UPDATE chunk SET embedding = NULL")
    if dim != embedder.DIM:
        conn.execute(f"ALTER TABLE chunk ALTER COLUMN embedding TYPE vector({embedder.DIM})")
    set_meta(conn, "embed_model", embedder.MODEL)
    conn.commit()
    n = embed_missing(conn)
    conn.execute("CREATE INDEX IF NOT EXISTS chunk_vec ON chunk USING hnsw (embedding vector_cosine_ops)")
    conn.commit()
    return n


def count_words(conn):
    conn.execute("DELETE FROM lex")
    conn.execute("INSERT INTO lex SELECT word, ndoc FROM ts_stat('SELECT tsv FROM section WHERE is_current')")
    conn.commit()


# ---------------------------------------------------------------- session laws and renumbering

def plain(h):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", h)).split())


def load_law_list(conn, session):
    _, b, _ = get(f"https://le.utah.gov/asp/passedbills/passedbills.asp?Session={session}")
    n, cur = 0, conn.cursor()
    for r in re.split(r'id="rowheader"', b.decode("utf-8", "replace"))[1:]:
        m = re.search(r'HREF="[^"]+">\s*([A-Z]+\d+)', r)
        td = [plain(x) for x in re.findall(r"<TD[^>]*>(.*?)</TD>", r, re.S | re.I)]
        if m and td and td[-1].lstrip("0").isdigit():
            cur.execute("INSERT INTO law (session, chapter, bill, title) VALUES (%s,%s,%s,%s) ON CONFLICT (session, chapter) DO UPDATE SET bill=excluded.bill, title=excluded.title",
                        (session, td[-1].lstrip("0"), m.group(1), td[0]))
            n += 1
    conn.commit()
    if not n:  # the code names laws of this session
        raise RuntimeError("the list is missing or empty")
    return n


def sessions_named(cur):
    cur.execute(r"SELECT DISTINCT m[1], m[2], m[3] FROM section, regexp_matches(history, 'Chapter [0-9]+, ([0-9]{4}) (General|Special) Session ?([0-9]*)', 'g') m WHERE corpus='code'")
    return sorted({y + ("GS" if k == "General" else "S" + (n or "1")) for y, k, n in cur.fetchall()}, reverse=True)


def load_laws(conn, failed):
    """Load the passed-bills list of every session the code names (1997 on; earlier lists are not online).
    The two newest years are read again each time, because their lists fill in as bills are signed.
    A list that cannot be read is added to failed."""
    cur = conn.cursor()
    cur.execute("SELECT DISTINCT session FROM law")
    have = {r[0] for r in cur.fetchall()}
    named = sessions_named(cur)
    recent = {s for s in named if s[:4] >= max((x[:4] for x in named), default="0")} | {s for s in have if s[:4] >= str(time.localtime().tm_year - 1)}
    for s in named:
        if (s not in have or s in recent) and s >= "1997":
            try:
                log(s, load_law_list(conn, s), "laws")
            except RuntimeError as e:
                failed.append(f"passed bills {s}: {e}")
                log("FAILED", failed[-1])


CITE = r"[0-9]+[A-Z]?-[0-9]+[a-z]{0,2}(?:\.[0-9]+)?-[0-9]+[a-z]?(?:\.[0-9]+)?(?:-[0-9]+)?"


def enrolled(session, bill):
    """[(old, new)], [(repealed cite, heading)], source url"""
    year = session[:4] if session.endswith("GS") else session
    old = [f"https://le.utah.gov/~{year}/bills/xmlEnrolled/{bill}.xml"] if session >= "2014" else []
    urls = [f"https://le.utah.gov/Session/{year}/bills/enrolled/{bill}.xml"] if session >= "2025" else old
    urls.append(f"https://le.utah.gov/~{year}/bills/{bill[0].lower()}billenr/{bill}.htm")
    for u in urls:
        st, b, _ = get(u)
        if st == 404 or len(b) < 2000:
            continue
        t = b.decode("utf-8", "replace")
        if u.endswith(".xml"):
            pairs = [(re.search(r' num="([^"]+)"', a).group(1), re.search(r' newnum="([^"]+)"', a).group(1))
                     for a in re.findall(r"<bsec [^>]*>", t) if ' newnum="' in a and ' num="' in a]
            gone = [(n, plain(x)) for n, x in re.findall(r'<repsec [^>]*num="([^"]+)"[^>]*>(.*?)</repsec>', t, re.S)]
        else:
            x = plain(t)
            pairs = [(o, n) for n, o in re.findall(rf"Section ({CITE}) ?, which is renumbered from Section ({CITE})", x)]
            gone, i = [], x.rfind("This bill repeals")
            if i >= 0:
                gone = [(n, h.strip()) for n, h in re.findall(rf"Section ({CITE}) ?, (.*?)(?= Section [0-9]|$)", x[i:i + 200000])]
        # Two bills that move the same sections settle it in a coordination clause.
        pairs += [(o, n) for n, o in re.findall(rf"Section ({CITE}) \(renumbered from Section ({CITE})\)", plain(t))]
        ok = re.compile(CITE + r"$")
        return ([(a, b) for a, b in dict.fromkeys(pairs) if a != b and ok.match(a) and ok.match(b)],
                [(a, b[:200]) for a, b in gone if ok.match(a)], u)
    return None, None, None


def renumber(conn, failed):
    """Scan every law that a current section names as its renumbering, and every passed recodification bill.
    A page that cannot be read is added to failed, and tried again next night."""
    load_laws(conn, failed)
    cur = conn.cursor()
    cur.execute(r"""SELECT DISTINCT m[2] || CASE WHEN m[3]='General' THEN 'GS' ELSE 'S' || coalesce(nullif(m[4],''),'1') END, m[1]
                    FROM section, regexp_matches(history, 'enumbered[^;]*Chapter ([0-9]+), ([0-9]{4}) (General|Special) Session ?([0-9]*)', 'g') m WHERE corpus='code'""")
    want = set(cur.fetchall())
    cur.execute("SELECT session, chapter FROM law WHERE title ~* 'recodif|renumber|reorganiz|revision of|codification'")
    want |= set(cur.fetchall())
    cur.execute("SELECT session, chapter FROM law_scan")
    want -= set(cur.fetchall())
    total = 0
    for s, ch in sorted(want, reverse=True):
        cur.execute("SELECT bill FROM law WHERE session=%s AND chapter=%s", (s, ch))
        r = cur.fetchone()
        pairs, status = [], "ok"
        if not r:
            # A new session's list gains rows until every bill is signed, so a miss there is retried next night.
            if s >= "2026":
                continue
            status = "no bill found for this chapter"
        else:
            try:
                pairs, gone, url = enrolled(s, r[0])
                if pairs is None and s[:4] >= str(time.localtime().tm_year - 1):  # normal for an old bill, not for a new one
                    raise RuntimeError("not online")
            except RuntimeError as e:
                failed.append(f"enrolled bill {s} {r[0]}: {e}")
                log("FAILED", failed[-1])
                continue
            if pairs is None:
                pairs, gone, status = [], [], "enrolled bill not online"
            cur.execute("DELETE FROM renumber WHERE session=%s AND chapter=%s", (s, ch))
            cur.executemany("INSERT INTO renumber (old_cite, new_cite, session, chapter, bill, bill_cite) VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                            [(a, b, s, ch, r[0], b) for a, b in pairs])
            cur.executemany("INSERT INTO repealed VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [(a, s, ch, r[0], h) for a, h in gone])
        cur.execute("INSERT INTO law_scan (session, chapter, found, status) VALUES (%s,%s,%s,%s) ON CONFLICT (session, chapter) DO UPDATE SET found=excluded.found, status=excluded.status, scanned_at=now()",
                    (s, ch, len(pairs), status))
        conn.commit()
        total += len(pairs)
        log(f"  {s} ch {ch} {r[0] if r else '-'}: {len(pairs)} renumbered, {status}")
    log(reconcile(conn), "renumberings published under another chapter than the bill printed")
    return total


def stem(cite):
    a, b, c = cite.split("-", 2)
    return a + "-" + b, c


def reconcile(conn):
    """HB 68 (2026) printed 63N-22-104, the code has it as 63N-24-104. Find such moved chapters by comparing, law by law,
    the numbers in the bill with the published sections that name that law as their renumbering."""
    cur = conn.cursor()
    cur.execute(r"""SELECT m[2] || CASE WHEN m[3]='General' THEN 'GS' ELSE 'S' || coalesce(nullif(m[4],''),'1') END, m[1], cite
                    FROM section, regexp_matches(history, 'enumbered[^;]*Chapter ([0-9]+), ([0-9]{4}) (General|Special) Session ?([0-9]*)', 'g') m
                    WHERE corpus='code' AND is_current""")
    code = collections.defaultdict(set)
    for s, ch, c in cur.fetchall():
        code[s, ch].add(c)
    cur.execute("SELECT session, chapter, bill_cite FROM renumber")
    bills = collections.defaultdict(set)
    for s, ch, c in cur.fetchall():
        bills[s, ch].add(c)
    n = 0
    for law, printed in bills.items():
        have = code.get(law, set())
        lost, kept, unknown = collections.defaultdict(set), set(), collections.defaultdict(set)
        for c in printed:
            if c in have:
                kept.add(stem(c)[0])
            else:
                lost[stem(c)[0]].add(stem(c)[1])
        for c in have - printed:
            unknown[stem(c)[0]].add(stem(c)[1])
        for to, tails in unknown.items():
            fits = sorted(((len(tails & t), frm) for frm, t in lost.items()
                           if frm not in kept and frm != to and frm.split("-")[0] == to.split("-")[0] and tails & t), reverse=True)
            if not fits or fits[0][0] < 0.8 * len(tails) or (len(fits) > 1 and fits[1][0] == fits[0][0]):
                continue
            frm = fits[0][1]
            cur.execute("UPDATE renumber SET new_cite = %s || substr(bill_cite, %s) WHERE session=%s AND chapter=%s AND bill_cite LIKE %s AND new_cite = bill_cite",
                        (to, len(frm) + 1, *law, frm + "-%"))
            n += cur.rowcount
            if cur.rowcount:
                log(f"  {law[0]} ch {law[1]}: bill chapter {frm} is published as {to} ({fits[0][0]} of {len(tails)} sections match, {cur.rowcount} moved)")
    conn.commit()
    return n


# ---------------------------------------------------------------- commands

def report(changes, failed):
    if changes:
        kinds = collections.Counter(k for _, _, k, _ in changes)
        head = ", ".join(f"{n} {k}" for k, n in kinds.most_common())
        titles = collections.Counter(parse_title(c) for _, c, _, _ in changes)
        lines = [head, "Titles: " + ", ".join(f"{t} ({n})" for t, n in titles.most_common(12))]
        lines += [f"{c} {k}: {catch[:90]}" for _, c, k, catch in changes[:12]]
        if len(changes) > 12:
            lines.append(f"... and {len(changes) - 12} more (recent_changes tool).")
        notify(f"Utah Code: {len(changes)} sections changed", "\n".join(lines))
    if failed:
        notify(f"utcode: {len(failed)} problems in the update", "\n".join(failed[:10]) + "\nLog: journalctl -u utcode-update", "high", "warning")


def parse_title(cite):
    return cite.split(",")[0] if cite.startswith("Article") else cite.split("-")[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["init", "update", "laws", "renumber", "embed", "reembed", "words", "stats"])
    ap.add_argument("--titles", help="update: only these code titles, e.g. 52,63G (for a trial load)")
    ap.add_argument("--seed", help="update: read title files from this folder (NN.xml + meta.json) instead of downloading")
    ap.add_argument("--no-notify", "--no-push", action="store_true")
    a = ap.parse_args()
    conn, failed = psycopg.connect(DSN), []
    if a.cmd in ("update", "laws", "renumber"):  # what reads from the Legislature's sites goes by their rules; those of the night before are kept
        _known.update(json.loads(get_meta(conn, "robots") or "{}"))
    if a.cmd == "init":
        sql = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")).read()
        conn.execute(sql.replace("vector(768)", f"vector({embedder.DIM})"))
        conn.commit()
    elif a.cmd == "update":
        only = {t.strip().upper() for t in a.titles.split(",")} if a.titles else None
        changes, failed = update(conn, a.seed, only)
        steps = [("embeddings", embed_missing), ("word counts", count_words)] + ([] if only else [("renumbering", lambda c: renumber(c, failed))])
        for what, fn in steps:
            try:
                fn(conn)
            except Exception as e:
                conn.rollback()
                failed.append(f"{what}: {e}")
                log("FAILED", failed[-1])
        log(f"{len(changes)} changes, {len(failed)} failures")
        if not a.no_notify:
            report(changes, failed)
    elif a.cmd == "laws":
        load_laws(conn, failed)
    elif a.cmd == "renumber":
        log(renumber(conn, failed), "renumberings stored")
    elif a.cmd == "embed":
        embed_missing(conn)
    elif a.cmd == "reembed":
        log(reembed(conn), "pieces embedded with", embedder.MODEL)
    elif a.cmd == "words":
        count_words(conn)
    if _known:
        set_meta(conn, "robots", json.dumps(_known))
        conn.commit()
    if a.cmd in ("stats", "init"):
        for q in ("SELECT corpus, count(*) FILTER (WHERE is_current), count(DISTINCT cite) FILTER (WHERE is_current) FROM section GROUP BY 1 ORDER BY 1",
                  "SELECT 'pieces', count(*), count(embedding) FROM chunk", "SELECT 'citations', count(*), count(DISTINCT to_cite) FROM xref",
                  "SELECT 'renumbered', count(*), count(DISTINCT old_cite) FROM renumber", "SELECT 'laws', count(*), count(DISTINCT session) FROM law",
                  "SELECT 'changes', count(*), max(seen_at)::date FROM change", "SELECT key, left(value, 90), '' FROM meta ORDER BY 1"):
            for r in conn.execute(q).fetchall():
                log(*r)
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
