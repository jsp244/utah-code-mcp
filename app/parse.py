"""Turn one le.utah.gov XML file (code title, constitution article, rule title) into section records."""
import hashlib
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime

BASE = "https://le.utah.gov"
SKIP = {"histories", "catchline", "effdate", "enddate", "contingent", "sinfo"}
LEVELS = ("title", "article", "chapter", "part")
# WordPerfect symbol set 4 (typographic symbols), the only set the code uses in quantity.
SYMBOLS = {("4", "0"): "●", ("4", "1"): "○", ("4", "2"): "■", ("4", "3"): "•",
           ("5", "24"): "☐", ("4", "6"): "§"}
SPECIAL = {"lt;": "<", "gt;": ">", "amp;": "&", "lt": "<", "gt": ">", "amp": "&"}
LABEL = re.compile(r"\([^()]*\)")


def squeeze(s):
    return " ".join((s or "").replace(" ", " ").split())


def to_date(s):
    s = squeeze(s)
    for f in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            pass
    return None


def label_of(number):
    """52-4-202(2)(a) -> (2)(a);  Article VI, Section 1(2)(a) -> (2)(a)"""
    i = number.find("(")
    return number[i:] if i >= 0 else ""


def bare_cite(ref):
    ref = squeeze(ref)
    i = ref.find("(")
    return (ref[:i] if i > 0 else ref).strip()


class Lines:
    """Collects text as (label, depth, text) lines."""

    def __init__(self):
        self.out, self.buf, self.label, self.depth, self.fresh = [], [], "", 0, True

    def add(self, s):
        if s:
            self.buf.append(s.replace(" ", " ").replace("\n", " "))

    def flush(self):
        t = re.sub(r"[ \t]+", " ", "".join(self.buf)).strip()
        self.buf = []
        if t or (self.fresh and self.label):
            self.out.append([self.label, self.depth, self.fresh, t])
            self.fresh = False


def walk(el, L, xrefs):
    L.add(el.text)
    for c in el:
        t = c.tag
        if t in SKIP:
            pass
        elif t == "subsection":
            L.flush()
            saved = (L.label, L.depth)
            L.label, L.depth, L.fresh = label_of(c.get("number", "")), saved[1] + 1, True
            walk(c, L, xrefs)
            L.flush()
            L.label, L.depth = saved
            L.fresh = False
        elif t in ("eol", "tab"):
            if t == "eol":
                L.flush()
            else:
                L.add(" ")
        elif t == "tbl":
            L.flush()
            for row in c.iter("row"):
                cells = [squeeze(cell_text(x, xrefs, L)) for x in row.findall("cell")]
                if any(cells):
                    L.add(" | ".join(x for x in cells if x))
                    L.flush()
        elif t in ("center", "right", "format"):
            if t != "right":
                L.flush()
            else:
                L.add(" ")
            walk(c, L, xrefs)
            if t != "right":
                L.flush()
        elif t == "char":
            L.add(SYMBOLS.get((c.get("set"), c.get("char")), "•"))
        elif t == "special":
            L.add(SPECIAL.get(c.get("type"), ""))
        elif t == "img":
            L.add("[image: %s]" % (c.get("alt") or "not shown"))
        else:  # xref, ext_ref, oldref, mid, marker, highlight, badspell, font, anything new
            if t == "xref" and c.get("refnumber"):
                ref = squeeze(c.get("refnumber"))
                xrefs.append((L.label, ref, bare_cite(ref)))
            walk(c, L, xrefs)
        L.add(c.tail)


def cell_text(el, xrefs, L):
    sub = Lines()
    sub.label = L.label
    walk(el, sub, xrefs)
    sub.flush()
    return " ".join(x[3] for x in sub.out)


def render(lines):
    """Text lines; a subsection with no words of its own is joined to its first child: (2)(a) Text."""
    rows, pending = [], ""
    for i, (label, depth, fresh, text) in enumerate(lines):
        own = LABEL.findall(label)[-1] if (fresh and label and LABEL.findall(label)) else ""
        if fresh and not text:
            nxt = lines[i + 1] if i + 1 < len(lines) else None
            if nxt and nxt[1] == depth + 1 and nxt[2]:
                pending += own
                continue
        lead = pending + own
        up = len(LABEL.findall(pending))
        pending = ""
        rows.append((label, "  " * max(0, depth - 1 - up) + (lead + " " if lead else "") + text))
    return rows


def section_url(corpus, cite, title, chapter):
    if corpus == "constitution":
        m = re.match(r"Article ([IVXLC]+)(?:, Section (\S+))?", cite)
        if m:
            art = m.group(1)
            return f"{BASE}/xcode/Article{art}/Article_{art},_Section_{m.group(2)}.html"
        return f"{BASE}/xcode/constitution.html"
    p = cite.split("-")
    if len(p) >= 3 and chapter:
        return f"{BASE}/xcode/Title{title}/Chapter{p[1]}/{p[0]}-{p[1]}-S{'-'.join(p[2:])}.html"
    return f"{BASE}/xcode/Title{title}/{title}.html"


def dates(el):
    e, x = el.find("effdate"), el.find("enddate")
    note = []
    eff = to_date(e.text) if e is not None else None
    end = to_date(x.text) if x is not None else None
    if e is not None and eff is None:
        note.append("Effective date as published: " + (squeeze("".join(e.itertext())) or "not given"))
    if x is not None and end is None:
        note.append("End date as published: " + (squeeze("".join(x.itertext())) or "not given"))
    kinds = {"CE": "Contingently effective", "CR": "Contingently repealed", "CS": "Contingently superseded"}
    for c in el.findall("contingent"):
        extra = squeeze("".join(c.itertext()))
        note.append(kinds.get(c.get("type"), "Contingent (%s)" % c.get("type")) + (": " + extra if extra else ""))
    return eff, end, (x.get("type") if x is not None else None), note


def parse(data, corpus):
    """bytes -> (number, name, [section dict])"""
    root = ET.fromstring(data)
    number = root.get("number") or ""
    name = squeeze("".join(root.find("catchline").itertext())) if root.find("catchline") is not None else ""
    out = []

    def visit(el, ctx, inh):
        eff, end, etype, note = dates(el)
        # A section inherits the dates of its part, chapter or title when it has none itself.
        eff, note = eff or inh[0], inh[3] + note
        if end is None:
            end, etype = inh[1], inh[2]
        if el.tag == "section":
            out.append(make(el, ctx, eff, end, etype, note))
            return
        if el.tag in LEVELS:
            cl = el.find("catchline")
            ctx = dict(ctx)
            ctx[el.tag] = (el.get("number") or "", squeeze("".join(cl.itertext())) if cl is not None else "")
        for c in el:
            if c.tag in LEVELS or c.tag == "section":
                visit(c, ctx, (eff, end, etype, note))

    def make(el, ctx, eff, end, etype, note):
        cite = squeeze(el.get("number"))
        if cite == "Article 0, Section 0":
            cite = "Preamble"
        L, xr = Lines(), []
        walk(el, L, xr)
        L.flush()
        rows = render(L.out)
        cl = el.find("catchline")
        catch = squeeze("".join(cl.itertext())) if cl is not None else ""
        hist = "; ".join(squeeze("".join(h.itertext())) for h in el.findall("histories/history"))
        chaps = [(m.get("sess"), squeeze(m.text)) for h in el.findall("histories/history") for m in h.iter("modchap")]
        t = ctx.get("title") or ctx.get("article") or (number, name)
        ch, pt = ctx.get("chapter", (None, None)), ctx.get("part", (None, None))
        body = "\n".join(r[1] for r in rows)
        # "(3)(a)" with no section number points inside the same section.
        xr = [(a, cite + b, cite) if b.startswith("(") else (a, b, c) for a, b, c in xr]
        rec = dict(corpus=corpus, cite=cite, title_num=t[0], title_name=t[1], chapter_num=ch[0], chapter_name=ch[1],
                   part_num=pt[0], part_name=pt[1], catchline=catch, body=body, history=hist, note="; ".join(note),
                   eff_date=eff, end_date=end, end_type=etype, sort_pos=len(out),
                   url=section_url(corpus, cite, t[0], ch[0]), rows=rows, xrefs=xr, chapters=chaps,
                   renumbered="enumbered" in hist)
        rec["hash"] = hashlib.sha256("\x1f".join([catch, body, hist, rec["note"]]).encode()).hexdigest()
        return rec

    visit(root, {}, (None, None, None, []))
    return number, name, out


def chunks(rec, limit=330):
    """Split at line starts so no piece is longer than about `limit` words (a longer single line stands alone,
    cut at sentence ends)."""
    pieces, cur, words, first = [], [], 0, ""

    def close():
        nonlocal cur, words, first
        if cur:
            pieces.append((first, "\n".join(cur)))
        cur, words, first = [], 0, ""

    for label, line in rec["rows"]:
        parts = [line]
        if len(line.split()) > limit:
            parts, acc, n = [], [], 0
            for s in re.split(r"(?<=[.;:])\s+", line):
                w = s.split()
                while len(w) > limit:
                    if acc:
                        parts.append(" ".join(acc))
                        acc, n = [], 0
                    parts.append(" ".join(w[:limit]))
                    w = w[limit:]
                if n + len(w) > limit and acc:
                    parts.append(" ".join(acc))
                    acc, n = [], 0
                acc.append(" ".join(w))
                n += len(w)
            if acc:
                parts.append(" ".join(acc))
        for p in parts:
            n = len(p.split())
            if words + n > limit:
                close()
            if not cur:
                first = label
            cur.append(p)
            words += n
    close()
    return pieces or [("", "")]


if __name__ == "__main__":
    import sys
    num, nm, secs = parse(open(sys.argv[1], "rb").read(), sys.argv[2] if len(sys.argv) > 2 else "code")
    want = sys.argv[3] if len(sys.argv) > 3 else None
    print(num, nm, len(secs))
    for s in secs:
        if want in (None, s["cite"]):
            print("\n##", s["cite"], s["catchline"], s["eff_date"], s["end_date"], s["end_type"], s["note"])
            print(s["body"] if want else s["body"][:200])
            if want:
                print(s["history"], s["url"], s["xrefs"][:8], [(c[0], len(c[1].split())) for c in chunks(s)])
