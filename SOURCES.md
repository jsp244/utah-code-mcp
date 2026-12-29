# Where everything comes from

Every source of this database: its address, what it fills, how often it is read, and how a single record leads back to it.
This page is for anyone who wants to check the data, or who has to build it again years from now.

The same list as a spreadsheet, with more detail: [data/sources.csv](data/sources.csv). Its column `run` names the command or step that reads
the source, `original` says where a copy is kept, and `back` how a record leads back. [tests/sources_test.py](tests/sources_test.py) checks that
no table, program or address is missing from the two.

Words in capital letters stand for something that changes:

- `TOKEN`: the public token of the Legislature's data service, setting `UTCODE_LE_TOKEN` (see [utcode.env.example](utcode.env.example)).
- `SESSION`: a session as the site names it, `2026GS` for a general session, `2021S2` for the second special session of 2021.
- `YEAR`: in the addresses of bills, the year of a general session (`2026`), or the name of a special session (`2021S2`).
- `BILL`: a bill as the site writes it, `HB0068` or `SB0172`.

## The sources

| Source | Address | Fills | Read | Good to know |
|---|---|---|---|---|
| **Utah Code, one XML file per title** (`code`) | <https://le.utah.gov/xcode/C_1800010118000101.html> (list of the titles), then `https://le.utah.gov/xcode/TitleNUMBER/VERSION.xml` for each title, for example <https://le.utah.gov/xcode/Title52/C52_1800010118000101.xml> | `source`, `section`, `xref` | automatic, nightly | a list with fewer than 80 titles counts as an error; not to be used: <https://le.utah.gov/xcode/C_1800010118000101.xml>, the whole code in one file, which is from 2014 |
| **Utah Constitution, one XML file per article** (`constitution`) | `https://glen.le.utah.gov/const/list/TOKEN` (list of the articles), then `https://glen.le.utah.gov/const/ANUMBER/TOKEN` for each article (A6 is Article VI, A0 the preamble) | `source`, `section`, `xref` | automatic, nightly | a list with fewer than 20 articles counts as an error |
| **Legislative Rules (House, Senate, Joint), one XML file per title** (`rules`) | `https://glen.le.utah.gov/rule/list/TOKEN` (list of the titles), then `https://glen.le.utah.gov/rule/TITLE/TOKEN` for each title (HR1, JR4, SR5 and so on) | `source`, `section`, `xref` | automatic, nightly | a list with fewer than 14 titles counts as an error |
| **Lists of passed bills: which bill is behind a chapter of the session laws** (`passed-bills`) | `https://le.utah.gov/asp/passedbills/passedbills.asp?Session=SESSION`, for example <https://le.utah.gov/asp/passedbills/passedbills.asp?Session=2026GS> | `law` | automatic, every session once, those of the two newest years every night | online from 1997 on; the list of 2016 gives a chapter number for only 187 of its 474 bills |
| **Enrolled bills since 2025, as XML: which sections they renumber or repeal** (`enrolled-xml`) | `https://le.utah.gov/Session/YEAR/bills/enrolled/BILL.xml`, for example <https://le.utah.gov/Session/2026/bills/enrolled/HB0068.xml> | `renumber`, `repealed`, `law_scan` | automatic, each law once, when the code names it as a renumbering or its title speaks of one |  |
| **Enrolled bills of 2014 to 2024, as XML** (`enrolled-xml-old`) | `https://le.utah.gov/~YEAR/bills/xmlEnrolled/BILL.xml`, for example <https://le.utah.gov/~2024/bills/xmlEnrolled/HB0015.xml> | `renumber`, `repealed`, `law_scan` | automatic, each law once | not every bill is there as XML, then the program reads the HTML; the database does not say which of the two it read |
| **Enrolled bills before 2014, and later ones without XML, as HTML** (`enrolled-html`) | `https://le.utah.gov/~YEAR/bills/hbillenr/BILL.htm` for House bills and `https://le.utah.gov/~YEAR/bills/sbillenr/BILL.htm` for Senate bills, for example <https://le.utah.gov/~2005/bills/hbillenr/HB0019.htm> | `renumber`, `repealed`, `law_scan` | automatic, each law once | three bills of 1997 are not online (HB 143, HB 520, SB 323) |

The nightly run is `utcode-update.timer`, 03:40 local time. By hand, `utcode update` does all of it; `utcode laws` reads only the lists of passed
bills, and `utcode renumber` these lists and the enrolled bills.

**The originals.** The program keeps no copy of the files it downloads. It keeps their checksum (`source.sha256`), and it keeps every text
that was ever in the database: when a section changes, the old text stays in table `section` with `is_current = false`.

**The rules of the sites.** Every run first reads <https://le.utah.gov/robots.txt> and <https://glen.le.utah.gov/robots.txt> (the second does
not exist, so everything there is open). The program never asks for a page that is closed to programs, and it waits at least as long as the
file asks for. None of the pages it needs was closed in December 2026.

## From a record back to its source

| Table | One record is | The way back |
|---|---|---|
| `section` | one version of a section | `url` is its page for people. `corpus` and `title_num` name the line in table `source`, and `source.url` is the file it was read from. |
| `xref` | one citation that the Legislature tagged | `section_id` is the section that holds it, `from_label` the subsection, `to_ref` the citation as written. |
| `source` | one file, as it was read last | `url` is the file, `sha256` its checksum, `last_modified` its date, `checked_at` the last look, `loaded_at` the last change. |
| `law` | one chapter of the session laws | `session` is the list it was read from, `bill` the bill. The bill's page: `https://le.utah.gov/~YEAR/bills/static/BILL.html`, for example <https://le.utah.gov/~2019/bills/static/SB0172.html>. |
| `renumber` | an old section number and the new one | `session` and `bill` give the address of the enrolled bill (see the table above). `bill_cite` is the number that the bill itself prints. |
| `repealed` | a section that a bill repealed | `session` and `bill`, as for `renumber`. |
| `law_scan` | one law that was searched for new numbers | `session` and `chapter`. `status` says whether its bill could be read, `scanned_at` when. |
| `change` | one difference that a nightly run noticed | `seen_at` is the night. `old_id` and `new_id` are the two texts in `section`. |

Made here from the others, so without a source of their own: `chunk` (pieces of the sections with their embeddings), `lex` (how many sections
hold a word) and `meta` (the name of the embedding model).

Examples of `section.url`: <https://le.utah.gov/xcode/Title52/Chapter4/52-4-S202.html>,
<https://le.utah.gov/xcode/ArticleVI/Article_VI,_Section_1.html>, <https://le.utah.gov/xcode/TitleJR4/Chapter2/JR4-2-S102.html>.

**Is this the right file?** `curl -s ADDRESS | sha256sum` gives the number in `source.sha256` as long as the Legislature has not changed the
file. A copy from somewhere else, an archive for example, can be proven the same way.

## If this has to be rebuilt from nothing

1. Install with `./install.sh` on Debian or Ubuntu (see [README](README.md#install)). It makes the database, its users, the settings file and
   the nightly timer.
2. Put the embedding service into `/etc/utcode.env`. The stored embeddings were made with `hf.co/ggml-org/embeddinggemma-2-GGUF:Q8_0`
   (<https://huggingface.co/ggml-org/embeddinggemma-2-GGUF>), 768 numbers each. Without the service everything works except the search by
   meaning; `utcode embed` makes up for it later.
3. Run `utcode update`. It takes about two hours, more than half of it waiting between requests. The order is: the three lists, 136 files, the
   embeddings, the word counts, 52 lists of passed bills, about 240 enrolled bills.
4. Compare `utcode stats` with the numbers under [Last check](#last-check). Then run `tests/web_check.py` (25 sections against the public
   pages) and `tests/rank_eval.py` (34 questions with known answers).

If an address has moved: all of them stand in `app/load.py` (`INDEX`, `GLEN`, `source_list`, `load_law_list`, `enrolled`). The links for people
are made by `section_url` in `app/parse.py`.

### What cannot be fetched again

- **Replaced texts and the log of changes.** The Legislature's files hold only the text of today. What was replaced since the first load is
  only here, in table `section` (`is_current = false`), and the log is only in table `change`. The program makes no second copy. Before an
  overhaul, save the database: `pg_dump -Fc utcode > utcode.dump`.
- **The dates on which this database first saw a text**: `section.first_seen`.
- **Wording from before the first load, December 21, 2026.** It was never here. The Legislature shows older versions at
  <https://le.utah.gov/UtahCode/historical.jsp>, and tables of old and new numbers at
  <https://le.utah.gov/lrgc/recodification.htm>.
- **What was never online:** the lists of passed bills before 1997, and three enrolled bills of 1997.

## Last check

**December 24, 2026.** Every fact leads back to a source. For 27 laws the bill itself could not be read.

| Table | Records | Without a way back |
|---|---:|---:|
| `source` | 136 | 0 |
| `section` | 28,664 | 0 |
| `xref` | 115,200 | 0 |
| `law` | 12,931 | 0 |
| `renumber` | 11,094 | 0 |
| `repealed` | 2,752 | 0 |
| `law_scan` | 262 | 27 (their bill could not be read, see below) |
| `change` | 0 | 0 |

- **Originals:** none are kept. Title 52, Article VI and Joint Rule 4 were downloaded again, and their checksums are those in `source`.
- **History:** no section had changed since the first load, so nothing would be lost by a rebuild on this day.
- **27 laws could not be searched for new section numbers.** 21 are from 1987 to 1996, and their lists are not online. 3 are bills of 1997 that
  are not online (HB 143, HB 520, SB 323). 3 are from 2016: chapters 271, 350 and 355, for the reason that follows.
- **The Legislature's list for 2016 has a gap.** It names 474 bills, but a chapter number for only 187 of them. So for 59 laws of 2016 that the
  code names, the bill is not known here. They stand in the history of 286 sections. For every other session since 1997, the list has
  each law that the code names.
- **Addresses:** every address on this page was asked for once, and all answered. For the enrolled bills of 2014 to 2024 more than one was tried,
  because not every bill is there as XML: HB 15 of 2024 is, HB 16 of 2014 and SB 172 of 2019 are not. SB 172 is there as HTML.

The same check again (`runuser -u postgres -- psql -d utcode`):

```sql
SELECT 'source' AS "table", count(*) AS records, count(*) FILTER (WHERE url = '' OR sha256 IS NULL) AS without FROM source
UNION ALL SELECT 'section', count(*), count(*) FILTER (WHERE url = '') FROM section
UNION ALL SELECT 'xref', count(*), count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM section s WHERE s.id = x.section_id AND s.url <> '')) FROM xref x
UNION ALL SELECT 'law', count(*), count(*) FILTER (WHERE session = '' OR bill = '') FROM law
UNION ALL SELECT 'renumber', count(*), count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM law l WHERE l.session = r.session AND l.chapter = r.chapter AND l.bill = r.bill)) FROM renumber r
UNION ALL SELECT 'repealed', count(*), count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM law l WHERE l.session = r.session AND l.chapter = r.chapter AND l.bill = r.bill)) FROM repealed r
UNION ALL SELECT 'law_scan', count(*), count(*) FILTER (WHERE status <> 'ok') FROM law_scan
UNION ALL SELECT 'change', count(*), count(*) FILTER (WHERE old_id IS NULL AND new_id IS NULL) FROM change;
```
