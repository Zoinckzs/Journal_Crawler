#!/usr/bin/env python3
"""
build_reading_list.py — a quiet, 1990s-flavoured journal reading list.

Queries PubMed E-utilities for recent articles in a configured set of journals
and writes ONE self-contained HTML file: no images, no scripts, no trackers,
no external requests when you open it. Abstracts hide behind a caret.

Standard library only. No pip install.

Usage
-----
  python3 build_reading_list.py                     # last 7 days, grouped by journal
  python3 build_reading_list.py --days 14           # wider window
  python3 build_reading_list.py --group topic       # group by topic instead
  python3 build_reading_list.py --wildcards 2       # how many adjacent journals to roll
  python3 build_reading_list.py --no-wildcards
  python3 build_reading_list.py --out ~/reading.html
  python3 build_reading_list.py --check             # verify each journal name resolves

Notes
-----
* PubMed indexing lags publication by roughly 1-3 days, and it does not index
  news, editorials-as-web-content, or most front-half magazine material from
  Nature/Science. This is a research-article reading list, not a news feed.
* Set NCBI_API_KEY in your environment to raise the rate limit from 3/sec to
  10/sec. Not required.
"""

import argparse
import html
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime

# --------------------------------------------------------------------------
# CONFIG — edit freely. 'q' is the PubMed [Journal] term; use the NLM/ISO
# abbreviation. Run --check after changing one.
# --------------------------------------------------------------------------

CORE_JOURNALS = [
    # name              q (PubMed journal)         topic
    ("Nature",          "Nature",                  "General science"),
    ("Science",         "Science",                 "General science"),
    ("PNAS",            "Proc Natl Acad Sci U S A","General science"),
    ("Cell",            "Cell",                    "Molecular & cell biology"),
    ("Nucleic Acids Research",       "Nucleic Acids Res",       "Molecular & cell biology"),
   # ("The Lancet",      "Lancet",                  "Clinical medicine"),
   # ("NEJM",            "N Engl J Med",            "Clinical medicine"),
    ("Trends in Biotechnology",      "Trends Biotechnol",      "Review-length, your field one step out"),
    ("Biotechnology & Bioengineering","Biotechnol Bioeng",     "Upstream/bioprocess engineering"),
    ("mAbs",                          "MAbs",                  "Antibody engineering and manufacture"),
    ("Nature Methods",                "Nat Methods",           "Method development across biology"),
    ("Methods in Enzymology",                "Methods Enzymol",       "Method development across biology"),
    #("eLife",                         "Elife",                 "Broad biology, open review"),
    #("PLoS Biology",                  "PLoS Biol",             "Broad biology, essay-friendly"),
    #("Protein Science",               "Protein Sci",           "Protein folding, stability, structure"),
    #("Nature Machine Intelligence",   "Nat Mach Intell",       "ML with a legible framing"),
    #("Patterns",                      "Patterns (N Y)",        "Data science, information structure"),
    #("Entropy",                       "Entropy (Basel)",       "Information theory, statistical mechanics"),
    #("Nature Physics",                "Nat Phys",              "Physics written for physicists, not specialists"),
    #("Reports on Progress in Physics","Rep Prog Phys",         "Long-form physics reviews"),
    #("Chaos",                         "Chaos",                 "Nonlinear dynamics, complex systems"),
    #("Nature Astronomy",              "Nat Astron",            "Cosmology and astrophysics"),
    ("Nature Reviews Molecular Cell Biology", "Nat Rev Mol Cell Biol", "Synthesis over primary data"),
    #("Journal of Biological Chemistry","J Biol Chem",          "Mechanistic biochemistry"),
]

# Rolled at random by the wildcard feature. Each is adjacent to your usual
# reading — close enough to be readable, far enough to be unfamiliar.
WILDCARD_POOL = [
    ("The Lancet",      "Lancet",                  "Clinical medicine"),
    ("NEJM",            "N Engl J Med",            "Clinical medicine"),  
  # ("Trends in Biotechnology",      "Trends Biotechnol",      "Review-length, your field one step out"),
    #("Biotechnology & Bioengineering","Biotechnol Bioeng",     "Upstream/bioprocess engineering"),
    #("mAbs",                          "MAbs",                  "Antibody engineering and manufacture"),
    ("Nature Methods",                "Nat Methods",           "Method development across biology"),
    ("eLife",                         "Elife",                 "Broad biology, open review"),
    ("PLoS Biology",                  "PLoS Biol",             "Broad biology, essay-friendly"),
    ("Protein Science",               "Protein Sci",           "Protein folding, stability, structure"),
    ("Nature Machine Intelligence",   "Nat Mach Intell",       "ML with a legible framing"),
    ("Patterns",                      "Patterns (N Y)",        "Data science, information structure"),
    ("Entropy",                       "Entropy (Basel)",       "Information theory, statistical mechanics"),
    ("Nature Physics",                "Nat Phys",              "Physics written for physicists, not specialists"),
    ("Reports on Progress in Physics","Rep Prog Phys",         "Long-form physics reviews"),
    ("Chaos",                         "Chaos",                 "Nonlinear dynamics, complex systems"),
    ("Nature Astronomy",              "Nat Astron",            "Cosmology and astrophysics"),
    #("Nature Reviews Molecular Cell Biology", "Nat Rev Mol Cell Biol", "Synthesis over primary data"),
    ("Journal of Biological Chemistry","J Biol Chem",          "Mechanistic biochemistry"),
]

# Background wash and accent per topic. Soft, but actually distinguishable.
TOPIC_COLORS = {
    "General science":          ("#e4ecf3", "#3f6382"),   # dusty blue
    "Molecular & cell biology": ("#e4efe4", "#45714c"),   # sage
    "Clinical medicine":        ("#f4e8e0", "#8d5942"),   # warm clay
    "Wildcard":                 ("#ece4f1", "#6a4d82"),   # soft plum
}
DEFAULT_COLORS = ("#efeae1", "#6b6256")                   # sand

LINK_PREF = "pubmed"   # set by --link

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
USER_AGENT = "build_reading_list/1.0 (personal reading list; stdlib urllib)"


# --------------------------------------------------------------------------
# PubMed access
# --------------------------------------------------------------------------

def _get(path, params, retries=3):
    key = os.environ.get("NCBI_API_KEY")
    if key:
        params = dict(params, api_key=key)
    url = f"{EUTILS}/{path}?{urllib.parse.urlencode(params)}"
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=45) as r:
                return r.read()
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"E-utilities request failed after {retries} tries: {last}")


def _throttle():
    time.sleep(0.11 if os.environ.get("NCBI_API_KEY") else 0.36)


def search_journal(q, days, retmax):
    """Return a list of PMIDs for recent articles in one journal."""
    term = f'"{q}"[Journal] AND "last {days} days"[EDAT]'
    raw = _get("esearch.fcgi", {
        "db": "pubmed", "term": term, "retmax": str(retmax),
        "sort": "pub_date", "retmode": "json",
    })
    _throttle()
    data = json.loads(raw.decode("utf-8", "replace"))
    return data.get("esearchresult", {}).get("idlist", [])


def _abstract_text(article):
    """Flatten AbstractText nodes, keeping NLM structured-abstract labels."""
    parts = []
    for node in article.iterfind("./Abstract/AbstractText"):
        label = node.get("Label")
        body = "".join(node.itertext()).strip()
        if not body:
            continue
        parts.append(f"{label.strip().title()}: {body}" if label else body)
    return "\n\n".join(parts)


def fetch_records(pmids):
    """Fetch and parse full records for a batch of PMIDs."""
    if not pmids:
        return []
    raw = _get("efetch.fcgi", {
        "db": "pubmed", "id": ",".join(pmids),
        "retmode": "xml", "rettype": "abstract",
    })
    _throttle()
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        print(f"  ! could not parse efetch XML: {e}", file=sys.stderr)
        return []

    out = []
    for cit in root.iterfind(".//PubmedArticle"):
        art = cit.find("./MedlineCitation/Article")
        if art is None:
            continue

        title = "".join(art.find("./ArticleTitle").itertext()).strip() \
            if art.find("./ArticleTitle") is not None else "(untitled)"
        title = re.sub(r"\s+", " ", title).strip().rstrip(".")

        pmid_node = cit.find("./MedlineCitation/PMID")
        pmid = pmid_node.text if pmid_node is not None else ""

        doi = ""
        for aid in cit.iterfind(".//ArticleId"):
            if aid.get("IdType") == "doi" and aid.text:
                doi = aid.text.strip()
                break

        authors = []
        for a in art.iterfind("./AuthorList/Author"):
            last = a.findtext("LastName")
            init = a.findtext("Initials") or ""
            if last:
                authors.append(f"{last} {init}".strip())
            elif a.findtext("CollectiveName"):
                authors.append(a.findtext("CollectiveName"))
        if len(authors) > 3:
            byline = f"{authors[0]} et al."
        else:
            byline = ", ".join(authors)

        ptypes = {(p.text or "").lower() for p in art.iterfind("./PublicationTypeList/PublicationType")}
        kind = ""
        for label, needle in (("Review", "review"), ("Editorial", "editorial"),
                              ("Comment", "comment"), ("News", "news"),
                              ("Letter", "letter")):
            if needle in ptypes:
                kind = label
                break

        date = ""
        ad = art.find("./ArticleDate") or art.find("./Journal/JournalIssue/PubDate")
        if ad is not None:
            y, m, d = ad.findtext("Year"), ad.findtext("Month"), ad.findtext("Day")
            date = "-".join([p for p in (y, m, d) if p])

        out.append({
            "title": title,
            "byline": byline,
            "abstract": _abstract_text(art),
            "doi": doi,
            "pmid": pmid,
            "kind": kind,
            "date": date,
            "pubmed_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            "doi_url": f"https://doi.org/{doi}" if doi else "",
            # Nature deposits DOIs into PubMed before registering them with
            # Crossref, so doi.org 404s on fresh content. nature.com serves the
            # suffix directly and does not depend on DOI registration.
            "pub_url": (f"https://www.nature.com/articles/{doi.split('/',1)[1]}"
                        if doi.startswith("10.1038/") else ""),
        })
    return out


def collect(journals, days, per_journal, verbose=True):
    """Fetch every configured journal. Returns list of (name, topic, records)."""
    groups = []
    for name, q, topic in journals:
        if verbose:
            print(f"  {name} ...", end="", flush=True)
        try:
            pmids = search_journal(q, days, per_journal)
            recs = fetch_records(pmids)
        except RuntimeError as e:
            print(f" failed ({e})", file=sys.stderr)
            groups.append((name, topic, []))
            continue
        if verbose:
            print(f" {len(recs)}")
        groups.append((name, topic, recs))
    return groups


# --------------------------------------------------------------------------
# HTML
# --------------------------------------------------------------------------

CSS = """
:root{--ink:#23221e;--faint:#6b6760;--rule:#d3cfc4;--paper:#faf7f0;--link:#38506b;}
*{box-sizing:border-box}
body{margin:0;padding:2.2rem 1.2rem 5rem;background:var(--paper);color:var(--ink);
 font:16px/1.55 Charter,"Bitstream Charter","Iowan Old Style",Georgia,serif;}
.wrap{max-width:46rem;margin:0 auto}
header{border-bottom:2px solid var(--ink);padding-bottom:.5rem;margin-bottom:.6rem}
nav a:nth-child(odd){color:#3f6382}
h1{font-size:1.45rem;margin:0;letter-spacing:.01em;font-weight:600}
.meta{color:var(--faint);font-size:.8rem;margin:.35rem 0 2rem}
.meta a{color:var(--faint)}
nav{font-size:.82rem;margin:-1.4rem 0 2rem;color:var(--faint)}
nav a{color:var(--link);text-decoration:none;border-bottom:1px dotted var(--rule)}
nav a:hover{border-bottom-style:solid}
section{background:var(--tint,#efeae1);border:1px solid rgba(0,0,0,.07);
 border-left:4px solid var(--accent,#6b6256);border-radius:3px;
 padding:1rem 1.15rem .4rem;margin:0 0 1.6rem}
h2{font-size:1.02rem;margin:0 0 .15rem;font-weight:600;letter-spacing:.02em;
 color:var(--accent,#23221e)}
.sub{color:var(--faint);font-size:.76rem;margin:0 0 .85rem}
ul{list-style:none;margin:0;padding:0}
li{padding:.5rem 0;border-top:1px solid rgba(0,0,0,.08)}
li:first-child{border-top:none}
a.t{color:var(--accent,var(--link));text-decoration:none;font-weight:500}
a.t:hover{text-decoration:underline}
.by{color:var(--faint);font-size:.8rem;margin-top:.15rem}
.alt{font-size:.72rem;margin-left:.45rem;white-space:nowrap}
.alt a{color:var(--faint);text-decoration:none;border-bottom:1px dotted var(--rule)}
.alt a:hover{color:var(--ink)}
.tag{display:inline-block;font-size:.68rem;letter-spacing:.06em;text-transform:uppercase;
 color:var(--accent,var(--faint));border:1px solid currentColor;opacity:.65;border-radius:2px;
 padding:0 .3rem;margin-left:.35rem;vertical-align:.08em}
details{margin-top:.3rem}
summary{cursor:pointer;color:var(--accent,var(--faint));font-size:.8rem;list-style:none;
 display:inline-block;user-select:none;padding:.3rem .2rem .3rem 0}
summary::-webkit-details-marker{display:none}
summary::before{content:"\\25B8  ";font-size:.75rem}
details[open] summary::before{content:"\\25BE  "}
summary:hover{color:var(--ink)}
.abs{font-size:.88rem;color:#3b3934;margin:.45rem 0 .3rem;padding-left:.9rem;
 border-left:2px solid var(--accent);opacity:.95;white-space:pre-wrap}
.empty{color:var(--faint);font-size:.85rem;padding:.2rem 0 .8rem}
footer{color:var(--faint);font-size:.76rem;border-top:1px solid var(--rule);
 margin-top:2.5rem;padding-top:.7rem}
@media print{body{background:#fff}section{background:#fff;break-inside:avoid}
 details{display:none}nav{display:none}}
"""


def esc(s):
    return html.escape(s or "", quote=True)


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def render_item(rec):
    primary = rec["doi_url"] if (LINK_PREF == "doi" and rec["doi_url"]) else rec["pubmed_url"]
    bits = [f'<li><a class="t" href="{esc(primary)}">{esc(rec["title"])}</a>']
    if rec["kind"]:
        bits.append(f'<span class="tag">{esc(rec["kind"])}</span>')

    alts = []
    if LINK_PREF != "doi":
        if rec["doi_url"]:
            alts.append(f'<a href="{esc(rec["doi_url"])}">doi</a>')
        if rec["pub_url"]:
            alts.append(f'<a href="{esc(rec["pub_url"])}">publisher</a>')
    else:
        alts.append(f'<a href="{esc(rec["pubmed_url"])}">pubmed</a>')

    line = " &middot; ".join(x for x in (esc(rec["byline"]), esc(rec["date"])) if x)
    if alts:
        line += ('  <span class="alt">' if line else '<span class="alt">') \
                + " &middot; ".join(alts) + "</span>"
    if line:
        bits.append(f'<div class="by">{line}</div>')

    if rec["abstract"]:
        bits.append(
            "<details><summary>abstract</summary>"
            f'<div class="abs">{esc(rec["abstract"])}</div></details>'
        )
    bits.append("</li>")
    return "".join(bits)


def render(groups, days, grouping, wildcard_notes, noindex=False):
    now = datetime.now().strftime("%d %B %Y, %H:%M")
    total = sum(len(r) for _, _, r in groups)

    nav = " &nbsp;·&nbsp; ".join(
        f'<a href="#{slug(n)}">{esc(n)}</a>' for n, _, _ in groups
    )

    body = []
    for name, topic, recs in groups:
        tint, accent = TOPIC_COLORS.get(topic, DEFAULT_COLORS)
        note = wildcard_notes.get(name)
        sub = f"{topic} &middot; {len(recs)} item{'' if len(recs)==1 else 's'}"
        if note:
            sub = f"Wildcard &middot; {esc(note)} &middot; {len(recs)} item{'' if len(recs)==1 else 's'}"
        body.append(f'<section id="{slug(name)}" '
                    f'style="--tint:{tint};--accent:{accent}">')
        body.append(f"<h2>{esc(name)}</h2>")
        body.append(f'<p class="sub">{sub}</p>')
        if recs:
            body.append("<ul>" + "".join(render_item(r) for r in recs) + "</ul>")
        else:
            body.append('<p class="empty">Nothing indexed in this window.</p>')
        body.append("</section>")

    robots = ('<meta name="robots" content="noindex, nofollow, noarchive">\n'
              if noindex else "")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
{robots}
<title>Reading list &mdash; {esc(now)}</title>
<style>{CSS}</style></head>
<body><div class="wrap">
<header><h1>Reading list</h1></header>
<p class="meta">{total} items &middot; last {days} days &middot; grouped by {grouping}
 &middot; built {esc(now)}</p>
<nav>{nav}</nav>
{"".join(body)}
<footer>Records from the NLM PubMed database via E-utilities. Titles link to the
PubMed record, which always resolves; the secondary links go to doi.org and, for
Nature content, to the publisher. A DOI held by PubMed is not always registered
with Crossref yet, so doi.org can return &ldquo;DOI not found&rdquo; on items
published in the last few days. Abstracts are the publisher-deposited text as
held by PubMed.</footer>
</div></body></html>
"""


def regroup_by_topic(groups):
    """Collapse per-journal groups into per-topic groups, journal noted per item."""
    order, buckets = [], {}
    for name, topic, recs in groups:
        if topic not in buckets:
            buckets[topic] = []
            order.append(topic)
        for r in recs:
            r = dict(r)
            r["byline"] = f"{name} &mdash; {r['byline']}" if r["byline"] else name
            buckets[topic].append(r)
    out = []
    for topic in order:
        items = sorted(buckets[topic], key=lambda r: r["date"], reverse=True)
        out.append((topic, topic, items))
    return out


# --------------------------------------------------------------------------

def main():
    p = argparse.ArgumentParser(description="Build a quiet journal reading list.")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--per-journal", type=int, default=25,
                   help="max items fetched per journal (default 25)")
    p.add_argument("--group", choices=("journal", "topic"), default="journal")
    p.add_argument("--wildcards", type=int, default=1,
                   help="how many adjacent journals to roll (default 1)")
    p.add_argument("--no-wildcards", action="store_true")
    p.add_argument("--out", default="reading_list.html")
    p.add_argument("--check", action="store_true",
                   help="verify every configured journal name resolves, then exit")
    p.add_argument("--noindex", action="store_true",
                   help="add a robots noindex meta tag; use when publishing to a "
                        "public URL you do not want search engines to list")
    p.add_argument("--link", choices=("pubmed", "doi"), default="pubmed",
                   help="what the title links to; pubmed always resolves, "
                        "doi.org 404s on content whose DOI is not yet registered")
    p.add_argument("--seed", type=int, help="fix the wildcard roll, for reproducibility")
    args = p.parse_args()

    if args.check:
        print("Checking journal names against PubMed (90-day window):\n")
        bad = 0
        for label, pool in (("core", CORE_JOURNALS), ("wildcard", WILDCARD_POOL)):
            print(f"[{label}]")
            for row in pool:
                name, q = row[0], row[1]
                try:
                    n = len(search_journal(q, 90, 1))
                except RuntimeError as e:
                    print(f"  ERROR  {name:42s} {e}")
                    bad += 1
                    continue
                mark = "ok    " if n else "EMPTY "
                if not n:
                    bad += 1
                print(f"  {mark} {name:42s} [Journal] = {q!r}")
            print()
        print("All journal names resolve." if not bad
              else f"{bad} name(s) returned nothing — check the NLM abbreviation.")
        return 0

    global LINK_PREF
    LINK_PREF = args.link

    rng = random.Random(args.seed)
    journals = list(CORE_JOURNALS)
    wildcard_notes = {}
    if not args.no_wildcards and args.wildcards > 0:
        picks = rng.sample(WILDCARD_POOL, min(args.wildcards, len(WILDCARD_POOL)))
        for name, q, note in picks:
            journals.append((name, q, "Wildcard"))
            wildcard_notes[name] = note

    print(f"Fetching {len(journals)} journals, last {args.days} days:")
    groups = collect(journals, args.days, args.per_journal)

    if args.group == "topic":
        groups = regroup_by_topic(groups)
        wildcard_notes = {}

    out = os.path.expanduser(args.out)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(render(groups, args.days, args.group, wildcard_notes,
                        noindex=args.noindex))

    total = sum(len(r) for _, _, r in groups)
    print(f"\nWrote {out} — {total} items.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
