"""utcode MCP server: the Utah Code, Constitution and Legislative Rules, read-only.

Streamable HTTP at http://UTCODE_HOST:UTCODE_PORT/mcp (default 127.0.0.1:8095). GET /health for a status line.
UTCODE_ALLOWED_HOSTS: comma-separated Host names clients may use (DNS-rebinding protection), e.g. utcode.example,10.0.0.5

People outside your network come in through a separate nginx entrance (see deploy/nginx-utcode.conf.example), which
marks their requests with X-Utcode-Gate: external and passes their token in X-Utcode-Token. Those requests need a
current token from UTCODE_TOKENS (managed with the utcode-token command); requests from your own network do not.
"""
import hashlib
import hmac
import json
import os
import re
from datetime import date, datetime
from typing import Annotated, Literal, Optional

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import Field
from starlette.responses import JSONResponse

import embedder

DSN = os.environ.get("UTCODE_DSN", "dbname=utcode")
HOST = os.environ.get("UTCODE_HOST", "127.0.0.1")
PORT = int(os.environ.get("UTCODE_PORT", "8095"))
NAMES = [h.strip() for h in os.environ.get("UTCODE_ALLOWED_HOSTS", "").split(",") if h.strip()]
TOKENS = os.environ.get("UTCODE_TOKENS", "/etc/utcode/tokens.json")
RENEW = os.environ.get("UTCODE_RENEW_MESSAGE", "Ask the person who gave you this address to renew it.")
MAX_CHARS = 40000

pool = ConnectionPool(DSN, min_size=1, max_size=8, open=False,
                      kwargs={"row_factory": dict_row, "options": "-c default_transaction_read_only=on -c statement_timeout=20000"})

INSTRUCTIONS = """The current Utah Code (statutes), Utah Constitution and Legislative Rules, copied nightly from le.utah.gov.
Use these tools for any question about what Utah law says; do not answer from memory.
- Quote the text returned here and give the section number (Utah Code 52-4-202(1)(a)) with its link.
- Read the whole section with get_section before stating what it requires; search results show only a passage.
- Check definitions: most chapters have a definitions section (often ending in -102 or -103).
- Mind the dates. A section can have two versions, the text in effect now and a pending one. Say which one you quote.
- A number that is not found is not proof that the law never existed: sections are renumbered and repealed.
- Not included: court decisions, administrative rules (R-numbers), city and county ordinances, bills that have not passed."""

mcp = FastMCP("utcode", instructions=INSTRUCTIONS, stateless_http=True, json_response=True, host=HOST, port=PORT,
              transport_security=TransportSecuritySettings(
                  enable_dns_rebinding_protection=True,
                  allowed_hosts=["127.0.0.1:*", "localhost:*"] + [x for h in NAMES for x in (h, h + ":*")],
                  allowed_origins=["http://127.0.0.1:*", "http://localhost:*"] + [f"{p}://{h}{port}" for h in NAMES for p in ("http", "https") for port in ("", ":*")]))
RO = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

# ---------------------------------------------------------------- helpers

CODE = re.compile(r"(?<![\w-])((?:[HJS]R)?\d+[A-Z]?(?:-\d+[a-z]{0,2}(?:\.\d+)?){1,2}(?:-[\da-z.]+)?)((?:\([0-9A-Za-z.]{1,8}\))*)")
CONST = re.compile(r"\bart(?:icle|\.)?\s+([IVXLC]+|\d+)\b[\s,]*(?:(?:section|sec\.?|§)\s*(\d+[A-Za-z.]*))?\s*((?:\([0-9A-Za-z.]{1,8}\))*)", re.I)
END = {"SC": "replaced", "RP": "repealed", "RN": "renumbered", "SN": "ends by sunset"}
FULL = {"code": "Utah Code", "constitution": "Utah Constitution", "rules": "Utah Legislative Rules"}


def to_roman(n):
    out = ""
    for v, r in ((10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        while n >= v:
            out, n = out + r, n - v
    return out


def read_cite(s):
    """Any common way of writing a citation -> (cite, subsection label) or None."""
    s = s.replace("§", " ").replace("–", "-").replace("‑", "-").strip()
    m = CONST.search(s)
    if m:
        art = to_roman(int(m.group(1))) if m.group(1).isdigit() else m.group(1).upper()
        return (f"Article {art}, Section {m.group(2)}" if m.group(2) else f"Article {art}"), m.group(3) or ""
    if re.search(r"\bpreamble\b", s, re.I):
        return "Preamble", ""
    m = CODE.search(s)
    if m:
        c = re.sub(r"^\d+[a-z]?", lambda x: x.group(0).upper(), m.group(1), count=1)
        return c.rstrip("."), m.group(2)
    m = re.search(r"\btitle\s+((?:[HJS]R)?\d+[A-Z]?)\b(?:[,\s]+chapter\s+(\d+[a-z]{0,2}))?(?:[,\s]+part\s+(\d+[a-z]?))?", s, re.I) or \
        re.fullmatch(r"\s*((?:[HJS]R)?\d{1,2}[A-Z]?)\s*()()", s, re.I)
    if m:
        return "-".join(x for x in (m.group(1).upper(), m.group(2), m.group(3)) if x), ""
    return None


def day(s):
    if not s:
        return date.today()
    for f in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s.strip(), f).date()
        except ValueError:
            pass
    raise ValueError("Give the date as YYYY-MM-DD.")


def d(x):
    return f"{x.month}/{x.day}/{x.year}"


def state(r, on):
    """(sort key, words) for how a version stands on a date."""
    if r["eff_date"] and r["eff_date"] > on:
        return 1, f"NOT YET IN EFFECT: takes effect {d(r['eff_date'])}"
    if r["end_date"] and r["end_date"] <= on:
        return 2, f"NO LONGER IN EFFECT: {END.get(r['end_type'], 'ended')} {d(r['end_date'])}"
    if r["end_date"]:
        return 0, f"In effect until {d(r['end_date'])}, then {END.get(r['end_type'], 'ended')}"
    return 0, "In effect"


def where(r):
    bits = []
    kind = "Title" if r["corpus"] != "constitution" else ""
    bits.append(f"{kind} {r['title_num']} {r['title_name']}".strip())
    if r["chapter_num"]:
        bits.append(f"Chapter {r['chapter_num'].split('-')[-1]} {r['chapter_name']}")
    if r["part_num"]:
        bits.append(f"Part {r['part_num'].split('-')[-1]} {r['part_name']}")
    return " > ".join(bits)


def name_of(r):
    return r["cite"] if r["corpus"] == "constitution" else f"{FULL[r['corpus']]} {r['cite']}"


def renumber_chain(cur, cite):
    """Where an old number went: [[(new, session, chapter, bill), ...], ...] following every step."""
    steps, todo, seen = [], [cite], {cite}
    while todo:
        cur.execute("SELECT * FROM renumber WHERE old_cite = ANY(%s) ORDER BY session, new_cite", (todo,))
        rows = cur.fetchall()
        steps += rows
        todo = [r["new_cite"] for r in rows if r["new_cite"] not in seen]
        seen |= set(todo)
    return steps


def session_name(s):
    return f"{s[:4]} General Session" if s.endswith("GS") else f"{s[:4]} Special Session {s[5:]}"


def law_words(r):
    return f"{r['bill']}, Chapter {r['chapter']}, {session_name(r['session'])}"


def printed(r):
    return f"; the bill itself says {r['bill_cite']}" if r["bill_cite"] and r["bill_cite"] != r["new_cite"] else ""


def not_found(cur, cite):
    """What is known about a number that is not in the current code."""
    out = [f"{cite} is not a section of the current Utah Code."]
    steps = renumber_chain(cur, cite)
    live = []
    if steps:
        out.append("It was renumbered:")
        for r in steps:
            out.append(f"- {r['old_cite']} became {r['new_cite']} ({law_words(r)}{printed(r)})")
        cur.execute("SELECT DISTINCT cite, catchline FROM section WHERE is_current AND cite = ANY(%s)", ([r["new_cite"] for r in steps],))
        live = cur.fetchall()
        for r in live:
            out.append(f"Now in the code as {r['cite']}: {r['catchline']}")
    cur.execute("SELECT DISTINCT new_cite, session, chapter, bill FROM renumber WHERE bill_cite=%s AND new_cite<>bill_cite", (cite,))
    for r in cur.fetchall():
        out.append(f"{law_words(r)} as passed printed this number for what the code publishes as {r['new_cite']}.")
        live.append({"cite": r["new_cite"]})
    cur.execute("SELECT * FROM repealed WHERE cite=%s ORDER BY session", (cite,))
    for r in cur.fetchall():
        out.append(f"Repealed by {law_words(r)}" + (f" (it was: {r['heading']})" if r["heading"] else ""))
    cur.execute("SELECT id, catchline, removed_at FROM section WHERE cite=%s AND NOT is_current ORDER BY removed_at DESC LIMIT 1", (cite,))
    r = cur.fetchone()
    if r:
        out.append(f"It was in the code until about {d(r['removed_at'])}: {r['catchline']}. section_history shows the old text.")
    if len(out) == 1:
        out.append("No renumbering or repeal is on record here either, but that does not prove the section never existed: it may have been "
                   "repealed or renumbered by a law this database has not read. Check https://le.utah.gov/lrgc/recodification.htm and "
                   "search_code before calling a citation wrong.")
        stem = cite.rsplit("-", 1)[0]
        cur.execute("SELECT DISTINCT cite, catchline, min(sort_pos) p FROM section WHERE is_current AND cite LIKE %s GROUP BY 1,2 ORDER BY 3 LIMIT 12", (stem + "-%",))
        near = cur.fetchall()
        if near:
            out.append(f"Sections that do exist in {stem}:")
            out += [f"- {r['cite']} {r['catchline']}" for r in near]
    return "\n".join(out), [r["cite"] for r in live]


def subsection(body, labels, want):
    """The lines of one subsection, with the lead-in lines above it."""
    lines = body.split("\n")
    out, hit = [], False
    for t, lab in zip(lines, labels):
        if lab == want or lab.startswith(want):
            out.append(t)
            hit = True
        elif not hit and (lab == "" or want.startswith(lab)):
            out.append(t)
    return "\n".join(out) if hit else None


_model = {}


def embed_query(cur, q):
    """The query vector, made with the same model as the stored text (the database records which one)."""
    if not embedder.enabled():
        raise RuntimeError("embeddings are off")
    if "m" not in _model:
        cur.execute("SELECT value FROM meta WHERE key='embed_model'")
        r = cur.fetchone()
        _model["m"] = r["value"] if r else embedder.MODEL
    return json.dumps(embedder.embed([embedder.query(q, _model["m"])], _model["m"], timeout=15)[0])


def freshness(cur):
    cur.execute("SELECT max(checked_at) c FROM source")
    c = cur.fetchone()["c"]
    return f"Copied from le.utah.gov, last checked {d(c)}." if c else "The database is empty."


def scope(title, corpus):
    sql, args = "", []
    if title:
        got = read_cite(title) or (title, "")
        n = got[0].split("-")
        sql += " AND s.title_num ILIKE %s"
        args.append(n[0])
        if len(n) > 1:
            sql += " AND s.chapter_num ILIKE %s"
            args.append("-".join(n[:2]))
    if corpus:
        sql += " AND s.corpus = %s"
        args.append(corpus)
    return sql, args


# Rankings merged by position (reciprocal rank fusion). Weights chosen with tests/rank_eval.py (EmbeddingGemma 2).
# W_ANY_ALONE replaces W_ANY when no embedding service answers, so keyword search carries more of the load.
RRF, W_MEANING, W_ALL, W_ANY, W_ANY_ALONE = 20, 1.0, 0.3, 0.0, 0.7
VEC = "embedding"  # the vector column (tests point this at another one)
ALL_WORDS = """SELECT s.id FROM section s, websearch_to_tsquery('english', %s) q WHERE s.is_current AND s.tsv @@ q{cond}
               ORDER BY ts_rank_cd(s.tsv, q, 1) DESC LIMIT 60"""
# Every word adds its rarity, more when it is in the heading; long sections are held back.
ANY_WORD = """WITH q AS (SELECT l.word, ln((SELECT count(*) FROM section WHERE is_current)::float / l.ndoc) idf
                          FROM lex l WHERE l.word = ANY(tsvector_to_array(to_tsvector('english', %s))))
              SELECT s.id FROM q JOIN section s ON s.tsv @@ quote_literal(q.word)::tsquery WHERE s.is_current{cond}
              GROUP BY s.id ORDER BY sum(q.idf * CASE WHEN s.tsv @@ (quote_literal(q.word) || ':A')::tsquery THEN 2.5 ELSE 1 END)
                                     / (4 + ln(1 + length(s.body))) DESC LIMIT 60"""


# ---------------------------------------------------------------- tools

@mcp.tool(annotations=RO)
def search_code(
    query: Annotated[str, Field(description="A question or topic in plain words, or in exact mode the literal words to look for.")],
    mode: Annotated[Literal["smart", "exact"], Field(description="smart ranks by meaning and keywords. exact lists EVERY section containing the literal words, with a true total: use it for 'which sections mention X' and before saying that nothing does.")] = "smart",
    title: Annotated[Optional[str], Field(description="Limit to a title or chapter, e.g. '59', '63G', '52-4', 'JR4'.")] = None,
    corpus: Annotated[Optional[Literal["code", "constitution", "rules"]], Field(description="Limit to statutes, the constitution or legislative rules.")] = None,
    limit: Annotated[int, Field(ge=1, le=50)] = 10,
    offset: Annotated[int, Field(ge=0)] = 0,
) -> str:
    """Search the Utah Code, Constitution and Legislative Rules. Returns passages with section numbers; read the full section with get_section."""
    today = date.today()
    cond, args = scope(title, corpus)
    with pool.connection() as conn, conn.cursor() as cur:
        if mode == "exact":
            q = " ".join(query.strip().strip('"').split())
            if len(q) < 3:
                return "Give at least 3 characters."
            pat = "%" + re.sub(r"([%_\\])", r"\\\1", q) + "%"
            base = f"FROM section s WHERE s.is_current AND (s.catchline || E'\\n' || s.body) ILIKE %s{cond}"
            cur.execute(f"SELECT count(*) n, count(DISTINCT s.cite) c {base}", [pat] + args)
            n = cur.fetchone()
            cur.execute(f"SELECT s.* {base} ORDER BY s.corpus, s.title_num, s.sort_pos LIMIT %s OFFSET %s", [pat] + args + [limit, offset])
            rows = cur.fetchall()
            out = [f'"{q}" appears in {n["c"]} current sections' + (f" ({n['n']} versions)" if n["n"] != n["c"] else "") +
                   (f"; showing {offset + 1} to {offset + len(rows)}" if rows else "") + ". " + freshness(cur)]
            for r in rows:
                hits = [t.strip() for t in r["body"].split("\n") if q.lower() in t.lower()]
                shown = []
                for t in hits[:3]:
                    i = t.lower().find(q.lower())
                    a, b = max(0, i - 160), i + len(q) + 160
                    shown.append("  > " + ("..." if a else "") + t[a:b] + ("..." if b < len(t) else ""))
                if len(hits) > 3:
                    shown.append(f"  > (+{len(hits) - 3} more places in this section)")
                out.append(f"\n{name_of(r)} {r['catchline']} [{state(r, today)[1]}]\n" + "\n".join(shown or ["  > (in the heading)"]))
            if offset + len(rows) < n["n"]:
                out.append(f"\nMore: offset={offset + len(rows)}")
            return "\n".join(out)

        score, best, notes = {}, {}, []
        got = read_cite(query)
        if got and re.search(r"\d+[A-Za-z]?-\d+[a-z]?(\.\d+)?-\d", got[0]) or (got and got[0].startswith("Article") and "Section" in got[0]):
            cur.execute("SELECT s.id FROM section s WHERE s.is_current AND lower(s.cite)=lower(%s)", (got[0],))
            ids = [r["id"] for r in cur.fetchall()]
            if ids:
                for i in ids:
                    score[i] = 10.0
            else:
                text, live = not_found(cur, got[0])
                notes.append(text)
                cur.execute("SELECT id FROM section WHERE is_current AND cite = ANY(%s)", (live,))
                for r in cur.fetchall():
                    score[r["id"]] = 10.0
        have_vec = False
        try:
            vec = embed_query(cur, query)
            cur.execute("SET LOCAL hnsw.ef_search = 200")
            cur.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
            cur.execute(f"SELECT c.section_id, c.label, c.body FROM chunk c JOIN section s ON s.id=c.section_id WHERE s.is_current{cond} "
                        f"ORDER BY c.{VEC} <=> %s::vector LIMIT 120", args + [vec])
            rank = 0
            for r in cur.fetchall():
                if r["section_id"] not in best:
                    best[r["section_id"]] = r
                    rank += 1
                    score[r["section_id"]] = score.get(r["section_id"], 0) + W_MEANING / (RRF + rank)
            have_vec = True
        except Exception as e:
            conn.rollback()
            notes.append(f"(Meaning-based search is unavailable right now, keyword results only: {type(e).__name__})")
        for weight, sql, a in ((W_ALL, ALL_WORDS, [query] + args), (W_ANY if have_vec else W_ANY_ALONE, ANY_WORD, [query] + args)):
            if not weight:
                continue
            cur.execute(sql.format(cond=cond), a)
            for i, r in enumerate(cur.fetchall(), 1):
                score[r["id"]] = score.get(r["id"], 0) + weight / (RRF + i)
        order = sorted(score, key=lambda i: -score[i])
        cur.execute("SELECT * FROM section WHERE id = ANY(%s)", (order,))
        rows = {r["id"]: r for r in cur.fetchall()}
        # Versions of one section are shown together, the one in effect first.
        groups = {}
        for i in order:
            groups.setdefault(rows[i]["cite"], []).append(rows[i])
        page = list(groups.items())[offset:offset + limit]
        for cite, rs in page:
            for r in rs:
                if r["id"] not in best:
                    cur.execute("SELECT label, body FROM chunk WHERE section_id=%s ORDER BY ts_rank_cd(to_tsvector('english', body), "
                                "(SELECT string_agg(quote_literal(l), ' | ')::tsquery FROM unnest(tsvector_to_array(to_tsvector('english', %s))) l)) DESC, seq LIMIT 1",
                                (r["id"], query))
                    best[r["id"]] = cur.fetchone() or {"label": "", "body": ""}
        out = notes + [f"{len(page)} sections, best match first. These are passages, not whole sections. " + freshness(cur)]
        for cite, rs in page:
            rs.sort(key=lambda r: state(r, today)[0])
            r = rs[0]
            b = best[r["id"]]
            t = b["body"]
            t = t if len(t) <= 900 else t[:900].rsplit(" ", 1)[0] + " ..."
            out.append(f"\n{name_of(r)} {r['catchline']} [{state(r, today)[1]}]\n{where(r)}\n{r['url']}\n" +
                       (f"Passage from {b['label']}:\n" if b["label"] else "") + t)
            cur.execute("SELECT eff_date FROM section WHERE is_current AND cite=%s AND corpus=%s AND eff_date > %s", (cite, r["corpus"], today))
            for x in cur.fetchall():
                if state(r, today)[0] == 0:
                    out.append(f"(A changed version takes effect {d(x['eff_date'])}.)")
        return "\n".join(out) if page else "\n".join(notes + ["Nothing found. Try other words, or mode='exact' for a literal phrase."])


@mcp.tool(annotations=RO)
def get_section(
    cite: Annotated[str, Field(description="Any usual form: '52-4-202', 'Utah Code § 52-4-202(1)(a)', 'Article VI, Section 1', 'JR4-1-101'. A title or chapter ('63G', '52-4') gives its table of contents.")],
    as_of: Annotated[Optional[str], Field(description="Date YYYY-MM-DD, to choose between the current and the pending text. Default today.")] = None,
    offset: Annotated[int, Field(ge=0, description="For very long sections: where to continue.")] = 0,
) -> str:
    """Full official text of a section (or one subsection), with its effective dates, amendment history and link. Follows renumbered sections to their new number."""
    got = read_cite(cite)
    if not got:
        return f"I could not read {cite!r} as a citation. Examples: 52-4-202, 63G-2-305(10), Article VI, Section 1, JR4-1-101, 52-4 (a chapter), 63G (a title)."
    num, sub = got
    on = day(as_of)
    with pool.connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM section WHERE is_current AND lower(cite)=lower(%s) ORDER BY sort_pos", (num,))
        rows = cur.fetchall()
        lead = ""
        if not rows:
            cur.execute("SELECT * FROM section WHERE is_current AND (lower(title_num)=lower(%s) OR lower(chapter_num)=lower(%s) OR lower(part_num)=lower(%s)) ORDER BY corpus, title_num, sort_pos", (num, num, num))
            toc = cur.fetchall()
            if toc:
                return contents(num, toc, on)
            text, live = not_found(cur, num)
            if len(live) != 1:
                return text
            lead = text + "\n\nCurrent text:\n\n"
            cur.execute("SELECT * FROM section WHERE is_current AND cite=%s ORDER BY sort_pos", (live[0],))
            rows, sub = cur.fetchall(), ""  # subsections often move too, so show the whole section
        rows.sort(key=lambda r: state(r, on)[0])
        r, others = rows[0], rows[1:]
        body = r["body"]
        if sub:
            part = subsection(body, r["labels"], sub)
            if part is None:
                lead += f"({num} has no subsection {sub} in this version; the whole section follows.)\n\n"
            else:
                body = part
        shown = body[offset:offset + MAX_CHARS]
        more = len(body) - offset - len(shown)
        if more > 0:
            shown = shown.rsplit("\n", 1)[0] if "\n" in shown else shown
            more = len(body) - offset - len(shown)
        cur.execute("SELECT DISTINCT old_cite, session, chapter, bill FROM renumber WHERE new_cite=%s ORDER BY session", (r["cite"],))
        formerly = cur.fetchall()
        cur.execute("SELECT DISTINCT new_cite, session, chapter, bill FROM renumber WHERE old_cite=%s ORDER BY session", (r["cite"],))
        reused = cur.fetchall()
        out = [f"{lead}{name_of(r)}{sub if sub and body is not r['body'] else ''}. {r['catchline']}",
               where(r), f"Status on {d(on)}: {state(r, on)[1]}" + (f". {r['note']}" if r["note"] else ""), "", shown, ""]
        if more > 0:
            out.append(f"[{more} characters left: call again with offset={offset + len(shown)}, or ask for one subsection]")
        if r["history"]:
            out.append("Last changed: " + r["history"])
        if formerly:
            out.append("Formerly: " + "; ".join(f"{x['old_cite']} ({law_words(x)})" for x in formerly))
        if reused:
            out.append("Careful, this number was used before: an earlier section with this number was moved to " +
                       "; ".join(f"{x['new_cite']} ({law_words(x)})" for x in reused))
        cur.execute("SELECT DISTINCT new_cite, session, chapter, bill FROM renumber WHERE bill_cite=%s AND new_cite<>bill_cite ORDER BY session", (r["cite"],))
        for x in cur.fetchall():
            out.append(f"Careful: {law_words(x)} as passed printed this number for a different section, which the code publishes as {x['new_cite']}.")
        for o in others:
            out.append(f"OTHER VERSION of this section: {state(o, on)[1]}. " +
                       (f"Read it with as_of={o['eff_date']}." if o["eff_date"] and o["eff_date"] > on else ""))
        out.append(f"Official text: {r['url']} . {freshness(cur)}")
        return "\n".join(out)


def contents(num, rows, on):
    r = rows[0]
    out = [f"{FULL[r['corpus']]}: contents of {num} ({len({x['cite'] for x in rows})} sections)"]
    many = len(rows) > 400
    last = (None, None)
    counts = {}
    for x in rows:
        counts[x["chapter_num"]] = counts.get(x["chapter_num"], 0) + 1
    seen = set()
    for x in rows:
        if x["chapter_num"] != last[0]:
            out.append(f"\nChapter {x['chapter_num']} {x['chapter_name']}" + (f" ({counts[x['chapter_num']]} sections)" if many else "") if x["chapter_num"] else f"\n{x['title_num']} {x['title_name']}")
        if many:
            last = (x["chapter_num"], None)
            continue
        if x["part_num"] and x["part_num"] != last[1]:
            out.append(f" Part {x['part_num'].split('-')[-1]} {x['part_name']}")
        last = (x["chapter_num"], x["part_num"])
        st = state(x, on)
        tag = "" if st[1] == "In effect" else f" [{st[1]}]"
        if (x["cite"], tag) not in seen:
            seen.add((x["cite"], tag))
            out.append(f"  {x['cite']} {x['catchline'][:140]}{tag}")
    if many:
        out.append("\nAsk for one chapter to see its sections.")
    return "\n".join(out)


@mcp.tool(annotations=RO)
def cited_by(
    cite: Annotated[str, Field(description="A section, or a chapter or title: '52-4-202', '52-4-202(1)', '63G-2'.")],
    limit: Annotated[int, Field(ge=1, le=200)] = 60,
    offset: Annotated[int, Field(ge=0)] = 0,
) -> str:
    """Every current section whose text cites the given section, chapter or title, from the citations the Legislature tagged. Also lists sections that still cite its former number."""
    got = read_cite(cite)
    if not got:
        return f"I could not read {cite!r} as a citation."
    num, sub = got
    with pool.connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT old_cite FROM renumber WHERE new_cite=%s", (num,))
        olds = [r["old_cite"] for r in cur.fetchall()]
        # An old number that is in use again belongs to its present section, not to this one.
        cur.execute("SELECT DISTINCT cite FROM section WHERE is_current AND cite = ANY(%s)", (olds,))
        olds = [o for o in olds if o not in {r["cite"] for r in cur.fetchall()}]
        names = [num.lower()] + [o.lower() for o in olds]
        cur.execute("""SELECT s.cite, s.corpus, s.catchline, s.title_num, min(s.sort_pos) p, array_agg(DISTINCT x.from_label || ' -> ' || x.to_ref) refs
                       FROM xref x JOIN section s ON s.id=x.section_id WHERE s.is_current AND lower(x.to_cite) = ANY(%s) AND lower(s.cite) <> lower(%s)
                       GROUP BY 1,2,3,4 ORDER BY 2,4,5""", (names, num))
        rows = cur.fetchall()
        if sub:
            rows = [r for r in rows if any(num + sub in x for x in r["refs"])]
        out = [f"{len(rows)} current sections cite {num}{sub}" + (f" (or its former number {', '.join(olds)})" if olds else "") + ". " + freshness(cur)]
        for r in rows[offset:offset + limit]:
            refs = [x if not x.startswith(" -> ") else x[4:] for x in r["refs"]]
            out.append(f"{r['cite']} {r['catchline'][:150]}\n    at " + "; ".join(refs[:6]) + (f"; +{len(refs) - 6} more" if len(refs) > 6 else ""))
        if len(rows) > offset + limit:
            out.append(f"More: offset={offset + limit}")
        if "-" not in num or len(num.split("-")) == 2:
            cur.execute("SELECT count(DISTINCT s.cite) n FROM xref x JOIN section s ON s.id=x.section_id WHERE s.is_current AND x.to_cite LIKE %s", (num + "-%",))
            out.append(f"(These cite {num} as a whole. {cur.fetchone()['n']} sections cite some section inside it.)")
        out.append("Only citations with a tagged number are counted; phrases like \"this chapter\" are not.")
        return "\n".join(out)


@mcp.tool(annotations=RO)
def section_history(
    cite: Annotated[str, Field(description="Section number, current or former: '17-81-402', '17-41-502'.")],
    show_old_text: Annotated[bool, Field(description="Include the full text of earlier versions kept in this database.")] = False,
) -> str:
    """Where a section came from and what has happened to it: last amending law and bill, former numbers, repeal, pending versions, and changes seen since this database began."""
    got = read_cite(cite)
    if not got:
        return f"I could not read {cite!r} as a citation."
    num, today = got[0], date.today()
    with pool.connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM section WHERE lower(cite)=lower(%s) ORDER BY is_current DESC, sort_pos", (num,))
        rows = cur.fetchall()
        cur_rows = [r for r in rows if r["is_current"]]
        out = []
        if not cur_rows:
            out.append(not_found(cur, num)[0])
        for r in cur_rows:
            out.append(f"{name_of(r)}. {r['catchline']}\n{state(r, today)[1]}. {r['note']}".rstrip() + f"\nLast changed: {r['history'] or 'not stated'}")
            for ch, y, kind, n in re.findall(r"Chapter (\d+), (\d{4}) (General|Special) Session ?(\d*)", r["history"]):
                s = y + ("GS" if kind == "General" else "S" + (n or "1"))
                cur.execute("SELECT * FROM law WHERE session=%s AND chapter=%s", (s, ch))
                b = cur.fetchone()
                if b:
                    out.append(f"  Chapter {ch}, {y} = {b['bill']} \"{b['title']}\" https://le.utah.gov/~{y if kind == 'General' else s}/bills/static/{b['bill']}.html")
        frontier, seen = [num], set()
        while frontier:
            cur.execute("SELECT * FROM renumber WHERE new_cite = ANY(%s) ORDER BY session DESC", (frontier,))
            back = [r for r in cur.fetchall() if (r["old_cite"], r["new_cite"]) not in seen]
            for r in back:
                seen.add((r["old_cite"], r["new_cite"]))
                out.append(f"Formerly {r['old_cite']}, renumbered {r['new_cite']} by {law_words(r)}")
            frontier = [r["old_cite"] for r in back]
        cur.execute("SELECT seen_at, kind, catchline FROM change WHERE lower(cite)=lower(%s) ORDER BY seen_at", (num,))
        for r in cur.fetchall():
            out.append(f"{d(r['seen_at'])}: {r['kind']} (seen by the nightly update)")
        for r in rows:
            if not r["is_current"]:
                out.append(f"Earlier version kept here, published until about {d(r['removed_at'])}: {r['history']}")
                if show_old_text:
                    out.append(r["body"][:MAX_CHARS])
        cur.execute("SELECT min(first_seen) f FROM section")
        out.append(f"The code itself names only the latest amendment. This database keeps every version published since {d(cur.fetchone()['f'])}; "
                   "for older wording see https://le.utah.gov/UtahCode/historical.jsp .")
        return "\n".join(out)


@mcp.tool(annotations=RO)
def recent_changes(
    days: Annotated[int, Field(ge=1, le=3650)] = 30,
    title: Annotated[Optional[str], Field(description="Limit to a title, e.g. '59'.")] = None,
    limit: Annotated[int, Field(ge=1, le=300)] = 100,
    offset: Annotated[int, Field(ge=0)] = 0,
) -> str:
    """Sections the nightly update saw added, changed or removed on le.utah.gov, newest first."""
    with pool.connection() as conn, conn.cursor() as cur:
        cond, args = "seen_at > now() - make_interval(days => %s)", [days]
        if title:
            cond += " AND (cite ILIKE %s OR cite ILIKE %s)"
            args += [title + "-%", title + ",%"]
        cur.execute(f"SELECT count(*) n FROM change WHERE {cond}", args)
        n = cur.fetchone()["n"]
        cur.execute(f"SELECT * FROM change WHERE {cond} ORDER BY seen_at DESC, id LIMIT %s OFFSET %s", args + [limit, offset])
        cur2 = cur.fetchall()
        cur.execute("SELECT min(first_seen) f FROM section")
        out = [f"{n} changes in the last {days} days (this database began {d(cur.fetchone()['f'])}). " + freshness(cur)]
        out += [f"{d(r['seen_at'])} {r['cite']} {r['kind']}: {r['catchline'][:140]}" for r in cur2]
        if offset + len(cur2) < n:
            out.append(f"More: offset={offset + len(cur2)}")
        return "\n".join(out)


# ---------------------------------------------------------------- outside access

_tokens = {"mtime": None, "list": []}


def token_list():
    try:
        m = os.stat(TOKENS).st_mtime
    except OSError:
        _tokens.update(mtime=None, list=[])
        return []
    if m != _tokens["mtime"]:
        with open(TOKENS) as f:
            _tokens.update(mtime=m, list=json.load(f).get("tokens", []))
    return _tokens["list"]


def check_token(tok):
    """(name, None) when the token is current; (None, message) otherwise. A token is good through its expiry day."""
    h = hashlib.sha256(tok.encode()).hexdigest()
    for t in token_list():
        if hmac.compare_digest(t["sha256"], h):
            exp = date.fromisoformat(t["expires"]) if t.get("expires") else None
            if exp and exp < date.today():
                return None, f"This access expired on {d(exp)}. {RENEW}"
            return t["name"], None
    return None, f"This access address is not valid. {RENEW}"


async def refuse(scope, receive, send, err):
    """Answer a refused request as an MCP error for that request, so the person's assistant shows the reason
    (MCP clients hide the body of an HTTP error status). Non-POST requests get a plain 403."""
    status, rid = 403, None
    if scope.get("method") == "POST":
        raw, more = b"", True
        while more and len(raw) < 70000:
            m = await receive()
            raw += m.get("body", b"")
            more = m.get("more_body", False)
        try:
            msg = json.loads(raw or b"null")
            msg = msg[0] if isinstance(msg, list) and msg else msg
            rid = msg.get("id") if isinstance(msg, dict) else None
            status = 200 if rid is not None else 202
        except ValueError:
            pass
    body = json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": -32001, "message": err}}).encode() if status != 202 else b""
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


class Gate:
    """Lets requests from the outside entrance through only with a current token."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            hdr = dict(scope.get("headers") or [])
            if hdr.get(b"x-utcode-gate") == b"external":
                try:
                    name, err = check_token(hdr.get(b"x-utcode-token", b"").decode("latin-1"))
                except (OSError, ValueError, KeyError) as e:
                    name, err = None, f"Access check failed ({type(e).__name__}). {RENEW}"
                if err:
                    await refuse(scope, receive, send, err)
                    print(f"outside request refused: {err}", flush=True)
                    return
                print(f"outside request: {name} {scope.get('method')} {scope.get('path')}", flush=True)
        await self.app(scope, receive, send)


@mcp.custom_route("/health", methods=["GET"])
async def health(request):
    try:
        with pool.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) sections, count(DISTINCT cite) cites FROM section WHERE is_current")
            r = cur.fetchone()
            cur.execute("SELECT count(*) FILTER (WHERE embedding IS NULL) waiting, count(*) pieces FROM chunk")
            r |= cur.fetchone()
            cur.execute("SELECT max(checked_at)::text checked FROM source")
            r |= cur.fetchone()
        return JSONResponse({"ok": True, **r})
    except Exception as e:
        return JSONResponse({"ok": False, "error": type(e).__name__}, status_code=503)


if __name__ == "__main__":
    import uvicorn
    pool.open()
    uvicorn.run(Gate(mcp.streamable_http_app()), host=HOST, port=PORT, log_level="warning")
