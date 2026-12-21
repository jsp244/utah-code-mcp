-- utcode database. Safe to run again. load.py init puts the embedding size in place of 768.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- One downloadable XML file: a code title, a constitution article or a legislative rule title.
CREATE TABLE IF NOT EXISTS source (
  corpus        text NOT NULL,            -- code | constitution | rules
  number        text NOT NULL,            -- 52, Article VI, JR4
  name          text NOT NULL DEFAULT '',
  url           text NOT NULL,
  last_modified text,                     -- as sent by le.utah.gov
  sha256        text,
  sections      int,
  checked_at    timestamptz,
  loaded_at     timestamptz,
  PRIMARY KEY (corpus, number)
);

-- One row per section version. A section with a pending change has two current rows
-- under the same cite: the old text with end_date, the new text with eff_date.
CREATE TABLE IF NOT EXISTS section (
  id           bigserial PRIMARY KEY,
  corpus       text NOT NULL,
  cite         text NOT NULL,             -- 52-4-202
  title_num    text NOT NULL,
  title_name   text NOT NULL,
  chapter_num  text,
  chapter_name text,
  part_num     text,
  part_name    text,
  catchline    text NOT NULL,
  body         text NOT NULL,
  labels       text[] NOT NULL DEFAULT '{}',  -- subsection label of each line in body
  history      text NOT NULL DEFAULT '',
  note         text NOT NULL DEFAULT '',  -- contingent effect and similar
  eff_date     date,                      -- NULL = already in effect
  end_date     date,                      -- NULL = no end date set
  end_type     text,                      -- SC superseded, RP repealed, RN renumbered, SN sunset
  sort_pos     int NOT NULL,              -- order inside the source file
  hash         text NOT NULL,
  url          text NOT NULL,
  is_current   boolean NOT NULL DEFAULT true,  -- still in the file the Legislature publishes
  first_seen   timestamptz NOT NULL DEFAULT now(),
  removed_at   timestamptz,
  tsv          tsvector GENERATED ALWAYS AS (
                 setweight(to_tsvector('english', catchline), 'A') ||
                 setweight(to_tsvector('english', coalesce(part_name,'') || ' ' || coalesce(chapter_name,'') || ' ' || title_name), 'C') ||
                 setweight(to_tsvector('english', body), 'D')) STORED
);
CREATE INDEX IF NOT EXISTS section_cite   ON section (cite);
CREATE INDEX IF NOT EXISTS section_cur    ON section (corpus, title_num) WHERE is_current;
CREATE INDEX IF NOT EXISTS section_tsv    ON section USING gin (tsv);
CREATE INDEX IF NOT EXISTS section_trgm   ON section USING gin ((catchline || E'\n' || body) gin_trgm_ops);

-- Search pieces. Long sections are split at subsection breaks, never mid-sentence.
CREATE TABLE IF NOT EXISTS chunk (
  id         bigserial PRIMARY KEY,
  section_id bigint NOT NULL REFERENCES section(id) ON DELETE CASCADE,
  seq        int NOT NULL,
  label      text NOT NULL DEFAULT '',    -- (2)(a) ... first subsection in this piece
  body       text NOT NULL,
  embedding  vector(768)
);
CREATE INDEX IF NOT EXISTS chunk_section ON chunk (section_id);
CREATE INDEX IF NOT EXISTS chunk_todo    ON chunk (id) WHERE embedding IS NULL;
CREATE INDEX IF NOT EXISTS chunk_vec     ON chunk USING hnsw (embedding vector_cosine_ops);

-- Citations, as the Legislature tagged them.
CREATE TABLE IF NOT EXISTS xref (
  section_id bigint NOT NULL REFERENCES section(id) ON DELETE CASCADE,
  from_label text NOT NULL,               -- subsection that holds the citation
  to_ref     text NOT NULL,               -- as cited: 52-4-202(1), 52-4, Title 52
  to_cite    text NOT NULL                -- without the subsection: 52-4-202
);
CREATE INDEX IF NOT EXISTS xref_to   ON xref (to_cite);
CREATE INDEX IF NOT EXISTS xref_from ON xref (section_id);

-- Old number -> new number, read from the enrolled bills.
CREATE TABLE IF NOT EXISTS renumber (
  old_cite text NOT NULL,
  new_cite text NOT NULL,
  session  text NOT NULL,
  chapter  text NOT NULL,
  bill     text NOT NULL,
  PRIMARY KEY (old_cite, new_cite, session, chapter)
);
CREATE INDEX IF NOT EXISTS renumber_new ON renumber (new_cite);
-- The number printed in the bill. Code editors sometimes publish a chapter under another number than the bill gave it.
ALTER TABLE renumber ADD COLUMN IF NOT EXISTS bill_cite text;
CREATE TABLE IF NOT EXISTS repealed (
  cite    text NOT NULL,
  session text NOT NULL,
  chapter text NOT NULL,
  bill    text NOT NULL,
  heading text NOT NULL DEFAULT '',
  PRIMARY KEY (cite, session, chapter)
);
-- Session-law chapter -> bill, from the passed-bills lists.
CREATE TABLE IF NOT EXISTS law (
  session text NOT NULL,
  chapter text NOT NULL,
  bill    text NOT NULL,
  title   text NOT NULL DEFAULT '',
  PRIMARY KEY (session, chapter)
);
-- Which chapters were already searched for renumberings.
CREATE TABLE IF NOT EXISTS law_scan (
  session text NOT NULL, chapter text NOT NULL, found int NOT NULL, status text NOT NULL,
  scanned_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (session, chapter)
);

-- What the nightly update saw change.
CREATE TABLE IF NOT EXISTS change (
  id         bigserial PRIMARY KEY,
  seen_at    timestamptz NOT NULL DEFAULT now(),
  corpus     text NOT NULL,
  cite       text NOT NULL,
  kind       text NOT NULL,               -- added | text changed | dates changed | removed
  catchline  text NOT NULL DEFAULT '',
  old_id     bigint,
  new_id     bigint
);
CREATE INDEX IF NOT EXISTS change_seen ON change (seen_at);
CREATE INDEX IF NOT EXISTS change_cite ON change (cite);

-- How many current sections hold each word, so that rare words count for more in keyword search.
CREATE TABLE IF NOT EXISTS lex (word text PRIMARY KEY, ndoc int NOT NULL);

-- Settings the data depends on, e.g. which model made the embeddings.
CREATE TABLE IF NOT EXISTS meta (key text PRIMARY KEY, value text NOT NULL);
