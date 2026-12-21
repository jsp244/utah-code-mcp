"""How high does search put the right section? 34 questions with known answers.

On the server, with the settings loaded:   set -a; . /etc/utcode.env; set +a
  runuser -u utcode_ro -- /opt/utcode/venv/bin/python /opt/utcode/tests/rank_eval.py [-v] [--grid] [--column embedding2 --model NAME]
--column/--model score another vector column (made with another embedding model) without touching the live one.
"""
import argparse
import itertools
import os
import re
import sys

sys.path.insert(0, os.environ.get("UTCODE_APP", "/opt/utcode"))
import server as S  # noqa: E402

QA = [("can a city council hold a closed meeting to discuss buying land", "52-4-205"),
      ("how long does a landlord have to return a security deposit", "57-17-3"),
      ("property tax exemption for primary residence", "59-2-103"),
      ("how many days does a government office have to answer a records request", "63G-2-204"),
      ("statute of limitations for suing on a written contract", "78B-2-309"),
      ("how many signatures are needed for a local referendum", "20A-7-601"),
      ("who can become a notary public", "46-1-3"),
      ("truth in taxation hearing before raising property taxes", "59-2-919"),
      ("what counts as a public body under the open meetings law", "52-4-103"),
      ("sales tax rate on groceries", "59-12-103"),
      ("what services can a special service district provide", "17D-1-201"),
      ("what must an impact fee analysis include", "11-36a-304"),
      ("notice a landlord must give before evicting a tenant", "78B-6-802"),
      ("losing a water right by not using it for seven years", "73-1-4"),
      ("how much home equity is protected from creditors", "78B-5-503"),
      ("what does a surviving spouse inherit when there is no will", "75-2-102"),
      ("individual income tax rate", "59-10-104"),
      ("can the governor veto a bill", "Article VII, Section 8"),
      ("right to bear arms", "Article I, Section 6"),
      ("power of the people to pass laws by initiative", "Article VI, Section 1"),
      ("driving with a blood alcohol concentration of .05", "41-6a-502"),
      ("legislator conflict of interest disclosure form", "20A-11-1604"),
      ("grounds for divorce", "30-3-1"),  # renumbered: counts if its new number is found
      ("petition to annex land into a city", "10-2-403"),
      ("do drivers have to yield to pedestrians in a crosswalk", "41-6a-1002"),
      ("GRAMA appeal to the chief administrative officer", "63G-2-401"),
      ("which records are protected from disclosure", "63G-2-305"),
      ("eminent domain when can property be taken", "78B-6-501"),
      ("penalty for violating the open meetings act closed meeting", "52-4-305"),
      ("open container of alcohol in a car", "41-6a-526"),
      ("minimum wage", "34-40-103"),
      ("texting while driving", "41-6a-1716"),
      ("bribery of a public official", "76-8-103"),
      ("homeowners association fines", "57-8a-208")]

ap = argparse.ArgumentParser()
ap.add_argument("-v", action="store_true", help="list each question's answer section first")
ap.add_argument("--grid", action="store_true", help="try a range of ranking weights")
ap.add_argument("--column", default="embedding")
ap.add_argument("--model", help="model that made --column (default: the one the database records)")
a = ap.parse_args()
S.VEC = a.column
if a.model:
    S._model["m"] = a.model

S.pool.open()
with S.pool.connection() as c, c.cursor() as cur:
    want = []
    for q, ans in QA:
        ok = {ans} | {r["new_cite"] for r in S.renumber_chain(cur, ans)}
        cur.execute("SELECT DISTINCT cite, catchline FROM section WHERE is_current AND cite = ANY(%s)", (list(ok),))
        rows = cur.fetchall()
        want.append((q, {r["cite"] for r in rows}))
        if a.v:
            print(ans, "|", q, "|", [(r["cite"], r["catchline"][:70]) for r in rows])


def run():
    ranks = []
    for q, ok in want:
        text = S.search_code(q, limit=20, offset=0)
        got = re.findall(r"^(?:Utah Code |Utah Legislative Rules )?(\S+-\S+-\S+|Article \S+, Section \S+)(?= .*\[)", text, re.M)
        ranks.append(next((i for i, g in enumerate(got, 1) if g in ok), 99))
    return ranks


def show(r):
    return (f"top1 {sum(x == 1 for x in r)}  top3 {sum(x <= 3 for x in r)}  top5 {sum(x <= 5 for x in r)}  "
            f"top10 {sum(x <= 10 for x in r)}  of {len(r)}  mrr {sum(1 / x for x in r) / len(r):.3f}")


if a.grid:
    res = []
    for rrf, w_all, w_any in itertools.product((5, 10, 20, 60), (0, .15, .3, .5), (0, .15, .3)):
        S.RRF, S.W_ALL, S.W_ANY = rrf, w_all, w_any
        r = run()
        res.append((round(sum(1 / x for x in r) / len(r), 3), rrf, w_all, w_any, show(r)))
    for x in sorted(res, reverse=True)[:12]:
        print(x)
else:
    r = run()
    print(show(r))
    print("missed or below 3rd:", [(q, x) for (q, _), x in zip(want, r) if x > 3])
sys.stdout.flush()
os._exit(0)  # the connection pool's threads would otherwise hold the exit
