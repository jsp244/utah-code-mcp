# utah-code-mcp

The whole current **Utah Code**, the **Utah Constitution** and the **Legislative Rules**, kept up to date every
night from le.utah.gov and served to AI assistants as an [MCP](https://modelcontextprotocol.io) server.
Claude Code, Codex, opencode, LibreChat or any other MCP client can then look up, search and quote Utah
law instead of answering from memory.

> Not legal advice, and not an official publication. The Office of Legislative Research and General Counsel
> publishes the official Utah Code at [le.utah.gov](https://le.utah.gov). Every answer links to the section there.

## What you get

Five read-only tools:

| Tool | What it does |
|---|---|
| `search_code` | Search in plain English (meaning + keywords), or `mode="exact"` to list **every** section containing a phrase, with a true count |
| `get_section` | Full text of a section or one subsection (`52-4-202(5)(a)`), its effective dates and amendment history; a title or chapter (`63G`, `52-4`) gives its table of contents; any common citation style works |
| `cited_by` | Every section whose text cites a given section, chapter or title |
| `section_history` | The law and bill that last changed it, former numbers, repeals, and the changes this install has seen |
| `recent_changes` | Sections the nightly update saw added, changed or removed |

Things it handles that a plain document search gets wrong:

- **Pending versions.** When a change takes effect later, the Legislature publishes both texts under one number.
  Both are kept, each with its dates, and answers say which one they quote. In December 2026, 143 sections
  had a second version.
- **Renumbered sections.** About 10,900 former numbers are read from the enrolled bills (1998 on). Ask for an old
  number and you get the new one, so a citation in an older document still resolves (`30-3-1` → `81-4-405`).
- **Chapters the code editors moved.** Sometimes the published code puts a bill's new chapter under another number
  than the bill printed. These are detected law by law, and the server warns when a number in a bill now
  belongs to a different section.
- **"Not found" is not "never existed".** A missing number gets its renumbering or repeal history when known,
  and the server tells the assistant not to call a citation wrong just because it is absent.
- **The old text stays.** Every version the nightly update replaces is kept, so you can see what changed.

Not included: court decisions, administrative rules (R-numbers), city and county codes, bills that have not passed,
and wording from before your first load.

## Requirements

- Debian 12/13 or Ubuntu 24.04+ (a small VM or container: 2+ cores, 2 GB RAM, 4 GB disk is plenty).
- For meaning-based search, an embedding model served by [Ollama](https://ollama.com), on this machine or another.
  Without one, search uses keywords only.
- Internet access to le.utah.gov.

## Install

```sh
git clone https://github.com/jsp244/utah-code-mcp.git
cd utah-code-mcp
sudo ./install.sh
```

The installer sets up PostgreSQL with pgvector, a Python virtual environment in `/opt/utcode`, a read-only
database user for the server, the `utcode-mcp` service, a nightly `utcode-update.timer`, and the `utcode` command.
Settings live in `/etc/utcode.env` (see [utcode.env.example](utcode.env.example)).

### Embedding model

The recommended model is Google's **EmbeddingGemma 2** (Apache 2.0). It needs a recent Ollama (tested with 0.40.25;
0.32 cannot load it):

```sh
ollama pull hf.co/ggml-org/embeddinggemma-2-GGUF:Q8_0
```

Then set `UTCODE_EMBED_URL` and `UTCODE_EMBED_MODEL` in `/etc/utcode.env`. `nomic-embed-text` also works with
any Ollama version, with somewhat weaker results. Other models: set `UTCODE_EMBED_DIM` to their vector size; the
prompt formats for EmbeddingGemma, nomic and Qwen3-Embedding are in [app/embedder.py](app/embedder.py).

### First load

```sh
sudo utcode update --titles 52    # optional: a one-title trial run, a minute or so
sudo utcode update                # everything
```

The full load downloads about 85 MB in 140 files, then embeds about 43,000 passages and reads a few hundred enrolled
bills for renumberings. The Legislature's `robots.txt` asks programs to wait ten seconds between requests, so plan on
about two hours: more than half of that is waiting, the rest is embedding and depends on your GPU. After that the
nightly run only fetches files that changed and takes about 20 minutes, nearly all of it waiting.

## Connect an assistant

The server speaks MCP over streamable HTTP at `http://HOST:8095/mcp`. By default it listens on 127.0.0.1 only.
To reach it from other machines, either set `UTCODE_HOST=0.0.0.0` and list the names clients use in
`UTCODE_ALLOWED_HOSTS`, or put a reverse proxy in front ([example](deploy/nginx-utcode.conf.example)). There is
no login: keep it on a private network.

```sh
# Claude Code
claude mcp add --scope user --transport http utcode http://HOST:8095/mcp
# Codex
codex mcp add utcode --url http://HOST:8095/mcp
```

opencode (`~/.config/opencode/opencode.json`):
```json
"mcp": { "utcode": { "type": "remote", "url": "http://HOST:8095/mcp" } }
```

LibreChat (`librechat.yaml`):
```yaml
mcpServers:
  utcode:
    type: streamable-http
    url: http://HOST:8095/mcp
    title: Utah Code
    timeout: 60000
    serverInstructions: true
mcpSettings:
  allowedAddresses:
    - HOST:8095        # LibreChat blocks private addresses unless listed
```

The server sends instructions with its tools: quote the returned text, read the whole section before
stating what it requires, mind the effective dates, and never treat a missing number as proof that a law
never existed.

## Sharing it with people outside your network

The server has no login of its own: on your network anyone can use it. To let a few people in from outside,
use the second entrance in [deploy/nginx-utcode.conf.example](deploy/nginx-utcode.conf.example) behind a tunnel
or reverse proxy that gives you a public https address:

- Every outside request needs a current **token**. Give each person their own:
  `sudo utcode-token add jane --days 90` prints the token (and, with `UTCODE_PUBLIC_URL` set, the full address
  `https://YOUR.NAME/mcp/TOKEN`). Only a hash is stored. `utcode-token list | extend NAME | revoke NAME`.
  When a token runs out, the assistant shows `UTCODE_RENEW_MESSAGE`.
- The token can be part of the address, so it works in every MCP client, including chat apps that only take a URL;
  clients that can send headers may use `Authorization: Bearer TOKEN` with `https://YOUR.NAME/mcp` instead.
- nginx limits each token to 30 requests a minute (short bursts allowed) and everyone together to 120, at most 4
  connections per token, and logs only the first characters of a token.
- Firewall the machine so only the tunnel can reach port 8080, and so the server cannot reach the rest of your
  network: then a flaw in the server software stops at this machine.

What a token gives is read access to public law, so a leaked one mostly costs you computing time; revoke it.

## Nightly update and alerts

`utcode-update.timer` runs at 03:40 local time. It asks le.utah.gov for each file with If-Modified-Since,
parses the ones that changed, records the differences, embeds new text and reads any new renumbering bills.
Set `UTCODE_NOTIFY_URL` (for example an [ntfy](https://ntfy.sh) topic) to get a message when sections change or
something fails. Log: `journalctl -u utcode-update`.

A list of titles, articles or rules that is missing or far too short is taken for an error, not for a repeal: that
night's run reports a failure and the copy you have stays as it is. A list of passed bills or a new enrolled bill that
cannot be read is reported too, and tried again the next night.

## Search quality

[tests/rank_eval.py](tests/rank_eval.py) asks 34 plain-English questions with known answers.
How often the right section comes back (December 2026 code):

| Setup | First | Top 3 | Top 5 | Top 10 |
|---|---|---|---|---|
| EmbeddingGemma 2 + keywords (default) | 21 | 29 | 31 | 31 |
| nomic-embed-text + keywords | 19 | 26 | 29 | 30 |
| Keywords only (no embedding service) | 11 | 14 | 15 | 18 |

The weights are at the top of [app/server.py](app/server.py); `rank_eval.py --grid` tries others, and
`--column/--model` scores a second set of embeddings without touching the live one.

## Where the data comes from

[SOURCES.md](SOURCES.md) lists every source with its address, what it fills, how often it is read, and how a single
record leads back to it. The same list as a spreadsheet: [data/sources.csv](data/sources.csv).

## Tests

The installer copies the tests to `/opt/utcode/tests`. As root:

```sh
set -a; . /etc/utcode.env; set +a
runuser -u utcode_ro -- /opt/utcode/venv/bin/python /opt/utcode/tests/rank_eval.py   # search quality
runuser -u utcode -- /opt/utcode/venv/bin/python /opt/utcode/tests/web_check.py      # 25 random sections vs the public pages, 9 minutes
/opt/utcode/venv/bin/python /opt/utcode/tests/ask.py get_section cite=52-4-202       # call any tool
```

[tests/change_test.py](tests/change_test.py) loads a title into a scratch database, edits it, and checks that
additions, amendments, date changes and removals are recorded, that `robots.txt` is obeyed, and that a missing list or
an unreadable page is reported and removes nothing (instructions at the top of the file).
[tests/robots_test.py](tests/robots_test.py) checks how a `robots.txt` is understood.

## How it works

- **Source:** the per-title XML files that le.utah.gov serves for its code pages
  (`/xcode/TitleNN/CNN_1800010118000101.xml`), plus the Legislature's developer API for the Constitution and
  rules. Do not use the single whole-code file `/xcode/C_1800010118000101.xml`: it looks current but dates from 2014.
- **robots.txt:** every run first reads the `robots.txt` of each host, the way
  [RFC 9309](https://www.rfc-editor.org/rfc/rfc9309.html) says. Pages that it closes to programs are never
  requested, and the wait between two requests to a host is at least the one it asks for (ten seconds on le.utah.gov in
  December 2026; the developer API has no `robots.txt` and gets two). A site that answers "not there" or "refused" (any
  4xx but 429) has no rules. If the file cannot be read, the rules of the night before count; without them the host is
  left alone that night. Then, or if the site ever closes a page that the update needs, the run reports a failure and
  the copy you have stays.
- **Parsing:** [app/parse.py](app/parse.py) turns each section into indented text with subsection labels, keeps
  every tagged citation, and inherits effective dates from parts and chapters. On the December 2026 code it loses
  no text (checked word for word against every section) and 25 of 25 random sections match the public web pages.
- **Storage:** PostgreSQL. One row per section version; long sections are split at subsection breaks into
  passages of at most 330 words for embedding (pgvector, HNSW index) and full-text search.
- **Search:** meaning (embeddings), all-words and any-word (weighted by how rare each word is) rankings merged by
  reciprocal rank fusion. A citation in the query goes straight to that section.
- **Renumbering:** for every law a section's history names as its renumbering, and every passed recodification
  bill, the enrolled bill is read for "which is renumbered from Section ..." (XML from 2014 on, HTML before).

## License

MIT for the code. The Utah Code itself is public law; this repository contains no copy of it.
