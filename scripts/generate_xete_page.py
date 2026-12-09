#!/usr/bin/env python3
"""Render xete.net guides from the topic queue, behind five quality gates.

  generate_xete_page.py build            gate every published guide and glossary entry, then write the site files
  generate_xete_page.py check [SLUG...]  gate drafts (published and queued) and glossary entries, write nothing
  generate_xete_page.py drip N           publish the next N queued guides that pass, then build
  generate_xete_page.py facts MCP_DIR    re-read tool names, parameters and env vars from xete-mcp

Build also writes /guides, /contents and /glossary, and adds the Contents and Glossary links to the
footer of every hand-written page. Glossary terms and definitions live in scripts/xete_index_terms.json.
Standard library only. Page styling is copied from pages/docs.html at build time.
"""
import argparse
import ast
import datetime
import html
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path

SITE = "https://xete.net"
OVERLAP_LIMIT = 0.25
STATUSES = ("published", "queued")
QUEUE_FIELDS = ("slug", "title", "category", "scenario_brief", "target_query", "status")
SHELL_COMMANDS = {"uvx", "pip", "curl", "claude", "solana", "solana-verify", "sha256sum",
                  "shasum", "export", "git", "cd", "cp", "chmod", "mkdir", "python3"}

FILLER = [
    r"in today's", r"rapidly evolving", r"\bdelv(e|es|ing)\b", r"\bcrucial\b",
    r"comprehensive guide", r"game[- ]chang", r"revolutioni[sz]", r"revolutionary",
    r"\bseamless", r"cutting[- ]edge", r"unlock the", r"\bleverag", r"\brobust\b",
    r"\bempower", r"\blandscape\b", r"\btapestry\b", r"in conclusion",
    r"it'?s (important|worth) (to note|noting)", r"whether you'?re", r"\bsupercharge",
]
NEVER = [
    (r"free messaging|messaging is free|sending is free|messages are free|free to send",
     "the site rule: no published text prices messaging"),
    (r"payment detector|GLdM82", "this program is not written about"),
]
CLAIMS = [
    r"un-?bannable", r"uncensorable", r"zero[- ]storage", r"subpoena[- ]proof",
    r"cannot be subpoenaed", r"only (ever )?sees ciphertext", r"agent guard",
    r"settles? atomically", r"atomic settlement", r"reproducible build", r"verified build",
    r"\baudited\b", r"military[- ]grade", r"\btrustless", r"bulletproof", r"\buntraceable",
    r"forward secrecy", r"\bguarantees?\b",
]
COINED = [r"escrow", r"claim ticket", r"\btickets?\b", r"identity (?:wallet|file)", r"permit server",
          r"spend ledger"]
NOT_DONE = [
    r"what we won(?:'|’)t", r"<h2>[^<]*(?:limits?\b(?! on)|not protect|cannot)",
    r"\bwe (?:won'?t|will not|have not|haven'?t|did not|didn'?t|cannot|can'?t|make no|made no|have made no)\b",
    r"\bnot (?:yet )?(?:been )?(?:independently |separately )?(?:tried|tested|built|measured|implemented|reproduced)\b",
    r"not (?:yet )?independently verified", r"has not been obtained", r"\b(?:offers|has) no (?:draft )?tool\b",
]
UNMEASURED = (r"\b(?:small|tiny|little|large|huge|big|fast|faster|slow|slower|quick|quickly|rapid|rapidly|"
              r"simple|simply|easy|easily|lightweight|cheap|expensive|heavy|minimal|trivial|trivially|"
              r"instant|instantly)\b")
NEW_PAGE_BANNED = [r"end-to-end", r"vibe[- ]coding"]
TERMS_FILE = "xete_index_terms.json"
INDEX_MAX = 6
INDEX_MIN_MENTIONS = 3
GENERATED = ("guides", "contents", "glossary")
CONTENTS_PATH, CONTENTS_NAME = "/contents", "Contents"
GLOSSARY_PATH, GLOSSARY_NAME = "/glossary", "Glossary and index"
FOOTER_LINKS = '<a href="/contents">Contents</a><a href="/glossary">Glossary</a>'
FOOTERS = ((r'(?s)(<div class="doors[^"]*">.*?)(\s*</div>)', FOOTER_LINKS),
           (r"(?s)(<footer>.*?)(\s*</footer>)", " · " + FOOTER_LINKS.replace("</a><a", "</a> · <a")))
LLMS_SECTIONS = r"(?ms)^## (?:Guides|Site index)\n.*?(?=^## |\Z)"
NEGATION = re.compile(r"\b(no|not|never|nor|neither|without|cannot|can't|isn't|aren't|doesn't|"
                      r"don't|won't|nothing|none|lacks?)\b", re.I)


class GateError(Exception):
    pass


def read(path):
    return Path(path).read_text(encoding="utf-8")


# ---------------------------------------------------------------- facts

def derive_facts(mcp_dir):
    """Tool signatures and env var names, read from the xete-mcp source itself."""
    package = Path(mcp_dir) / "src" / "xete_mcp"
    tree = ast.parse(read(package / "server.py"))
    tools = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not any("mcp.tool" in ast.unparse(d) for d in node.decorator_list):
            continue
        args = node.args.args
        required = len(args) - len(node.args.defaults)
        tools[node.name] = {"params": [a.arg for a in args],
                            "required": [a.arg for a in args[:required]]}
    env = set()
    for source in package.glob("*.py"):
        env.update(re.findall(r"XETE_[A-Z0-9_]*[A-Z0-9]", read(source)))
    version = re.search(r'^version = "([^"]+)"', read(Path(mcp_dir) / "pyproject.toml"), re.M)
    return {"tools": dict(sorted(tools.items())), "env": sorted(env), "version": version.group(1)}


# ---------------------------------------------------------------- text

def strip_blocks(markup):
    return re.sub(r'(?s)<(style)\b.*?</\1>|<div class="codeblock">.*?</div>|<!--.*?-->', " ", markup)


def prose(markup):
    text = re.sub(r"<[^>]+>", " ", strip_blocks(markup))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def sentences(markup):
    blocks = re.sub(r"</(p|h1|h2|h3|li|div|section)>", "\n", strip_blocks(markup))
    for line in blocks.split("\n"):
        text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", line))).strip()
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            if sentence:
                yield sentence


def grams(text, n=4):
    words = re.findall(r"[a-z0-9%_']+", text.lower())
    return Counter(tuple(words[i:i + n]) for i in range(len(words) - n + 1))


def overlap(new, other):
    """(jaccard, cosine, containment) of two 4-gram counters; containment is share of `new`."""
    if not new or not other:
        return 0.0, 0.0, 0.0
    shared = set(new) & set(other)
    jaccard = len(shared) / len(set(new) | set(other))
    dot = sum(new[g] * other[g] for g in shared)
    cosine = dot / (math.sqrt(sum(v * v for v in new.values())) *
                    math.sqrt(sum(v * v for v in other.values())))
    containment = sum(new[g] for g in shared) / sum(new.values())
    return jaccard, cosine, containment


def codeblocks(markup):
    return [html.unescape(re.sub(r"<[^>]+>", "", block)) for block in
            re.findall(r'(?s)<div class="codeblock">(.*?)</div>', markup)]


# ---------------------------------------------------------------- gate 1: real identifiers

def split_arguments(inside):
    parts, depth, quote, current = [], 0, "", ""
    for char in inside:
        if quote:
            quote = "" if char == quote else quote
        elif char in "\"'":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(current)
            current = ""
            continue
        current += char
    parts.append(current)
    return [p.strip() for p in parts if p.strip()]


def calls(text):
    for match in re.finditer(r"\b(xete_[a-z_]+)\(", text):
        depth, i = 1, match.end()
        while i < len(text) and depth:
            depth += {"(": 1, ")": -1}.get(text[i], 0)
            i += 1
        yield match.group(1), split_arguments(text[match.end():i - 1])


def shell_lines(block):
    """Lines starting `$ `, with backslash continuations joined."""
    joined = re.sub(r"\\\n\s*", " ", block)
    return [line[2:].strip() for line in joined.split("\n") if line.startswith("$ ")]


def check_identifiers(markup, facts):
    errors = []
    text = html.unescape(re.sub(r"<[^>]+>", " ", markup))
    tools, env = facts["tools"], set(facts["env"])
    for name in sorted(set(re.findall(r"\bxete_[a-z_]*[a-z]", text))):
        if name not in tools and name not in facts["other_names"]:
            errors.append("unknown tool name: %s" % name)
    for name in sorted(set(re.findall(r"\bXETE_[A-Z0-9_]*[A-Z0-9]", text))):
        if name not in env:
            errors.append("unknown env var: %s" % name)
    known = set(facts["addresses"])
    for token in re.findall(r"(?<!\w)[1-9A-HJ-NP-Za-km-z]{32,90}(?!\w)", text):
        looks_like_key = re.search(r"\d", token) and re.search(r"[A-Z]", token)
        if looks_like_key and token not in known:
            errors.append("unknown on-chain address: %s" % token)
    for token in re.findall(r"\b[0-9a-f]{40,64}\b", text):
        if token not in facts["hashes"]:
            errors.append("unknown hash: %s" % token)
    for name, arguments in calls(text):
        if name not in tools:
            continue
        spec, positional, given = tools[name], 0, []
        for argument in arguments:
            keyword = re.match(r"([a-z_][a-z0-9_]*)\s*=(?!=)", argument)
            if keyword:
                given.append(keyword.group(1))
            else:
                positional += 1
        for parameter in given:
            if parameter not in spec["params"]:
                errors.append("%s has no parameter %r" % (name, parameter))
        if positional > len(spec["params"]):
            errors.append("%s given too many arguments" % name)
        if arguments:
            supplied = set(spec["params"][:positional]) | set(given)
            for parameter in spec["required"]:
                if parameter not in supplied:
                    errors.append("%s call is missing required %r" % (name, parameter))
    for block in codeblocks(markup):
        if '"mcpServers"' in block:
            errors.extend(check_mcp_config(block, env))
        for line in shell_lines(block):
            words = [w for w in line.split() if not re.match(r"[A-Z_][A-Z0-9_]*=", w)]
            if words and words[0] not in SHELL_COMMANDS:
                errors.append("shell command not on the allow-list: %s" % words[0])
            if words[:1] == ["uvx"] and words[1:2] != ["xete-mcp"]:
                errors.append("uvx runs something other than xete-mcp: %s" % line)
    for path in re.findall(r"https://xete\.net(/[A-Za-z0-9_./<>-]*)", text):
        path = path.rstrip(".")
        if not any(path == p or (p.endswith("/*") and path.startswith(p[:-1]))
                   for p in facts["paths"]):
            errors.append("unknown xete.net path: %s" % path)
    return errors


def check_mcp_config(block, env):
    try:
        config = json.loads(block[block.index("{"):block.rindex("}") + 1])
        servers = config["mcpServers"]
    except (ValueError, KeyError) as error:
        return ["MCP config does not parse as JSON: %s" % error]
    errors = []
    for server in servers.values():
        if server.get("command") != "uvx" or server.get("args") != ["xete-mcp"]:
            errors.append('MCP config must be "command": "uvx", "args": ["xete-mcp"]')
        for key in server.get("env", {}):
            if key not in env:
                errors.append("MCP config sets unknown env var: %s" % key)
    return errors


# ---------------------------------------------------------------- gate 4: filler and caveats

def check_voice(markup):
    errors = []
    text = prose(markup)
    for pattern in FILLER:
        found = re.search(pattern, text, re.I)
        if found:
            errors.append("filler phrase: %r" % found.group(0))
    everything = html.unescape(re.sub(r"<[^>]+>", " ", markup))
    for pattern, why in NEVER:
        found = re.search(pattern, everything, re.I)
        if found:
            errors.append("banned: %r (%s)" % (found.group(0), why))
    for sentence in sentences(markup):
        if sentence.endswith("?"):
            continue
        for pattern in CLAIMS:
            found = re.search(pattern, sentence, re.I)
            if found and not NEGATION.search(sentence):
                errors.append("unqualified claim %r in: %s" % (found.group(0), sentence[:120]))

    unescaped = html.unescape(markup)
    for pattern in NOT_DONE:
        found = re.search(pattern, unescaped, re.I)
        if found:
            errors.append("says what is missing or undone: %r" % found.group(0))
    if not re.search(r'<p class="answer">', markup):
        errors.append('needs a <p class="answer"> direct answer at the top')

    def need(trigger, required, why):
        if re.search(trigger, everything, re.I) and not re.search(required, everything, re.I):
            errors.append("missing caveat: %s" % why)

    need(r"XETE_SOL_KEYPAIR", r"dedicated|low[- ]balance",
         "XETE_SOL_KEYPAIR needs the dedicated low-balance wallet warning")
    pays_by_name = r"(?s)(?=.*(%[a-z]|%name|%alias))(?=.*xete_(settle_create|draft_settlement_tx|verify_settlement_tx))"
    if re.search(pays_by_name, everything):
        need(r"", r"two\s+(differently[- ]configured|independent|separate|distinct|solana)[^.]{0,40}(endpoint|rpc)",
             "paying a %name requires two differently-configured RPC endpoints")
    need(r"end-to-end|AES-256-GCM", r"subject[^.]{0,80}(not encrypted|unencrypted|in the clear|plain)|(unencrypted|plaintext) subject",
         "encryption claims must say the subject line is not encrypted")
    need(r"24[- ]hour", r"backup|live (database|store)",
         "24-hour deletion must say it applies to the live database")
    need(r"xete_settle_create|xete_draft_settlement_tx", r"reclaim",
         "settlement pages must say the depositor can reclaim before the claim")
    return errors


NAMES = r"alias|%name|on-chain name|name claim|claim(?:ing)? a name|name registr"


def check_shape(entry, fragment):
    """The page answers the search in the reader's words before it shows xete."""
    errors = []
    plain = prose(re.sub(r"(?s)<code>.*?</code>", " ", fragment))
    for pattern in COINED:
        found = re.search(pattern, plain + " " + entry["title"] + " " + entry["slug"], re.I)
        if found:
            errors.append("our own term, use a standard one: %r" % found.group(0))
    if not entry.get("names_topic"):
        found = re.search(NAMES, plain, re.I)
        if found:
            errors.append("name wording is on hold outside the name pages: %r" % found.group(0))
    if not entry.get("names_xete"):
        answer = re.search(r'(?s)<p class="answer">(.*?)</p>', fragment)
        lead = entry["title"] + " " + (prose(answer.group(1)) if answer else "")
        if re.search(r"xete|%[a-z]", lead, re.I):
            errors.append("title and opening answer must be in general terms, without xete names")
        if len(re.split(r"xete", prose(fragment), flags=re.I)[0].split()) < 120:
            errors.append("answer the question generally (120+ words) before introducing xete")
    if "<h2>Install xete-mcp</h2>" not in fragment or "uvx xete-mcp" not in fragment:
        errors.append("needs an 'Install xete-mcp' section with the install command")
    return errors


def check_term(item):
    """Gate for one glossary entry. Every message names the term."""
    term, meaning = item.get("term"), item.get("def", "")
    unknown = sorted(set(item) - {"term", "match", "cs", "def"})
    if not isinstance(term, str) or not term.strip():
        return ["glossary entry without a term: %r" % item]
    errors = ["term %r: unknown field %s" % (term, field) for field in unknown]
    if not isinstance(meaning, str):
        return errors + ["term %r: def must be text" % term]
    try:
        re.compile(item.get("match") or "x")
    except re.error as error:
        errors.append("term %r: match pattern does not compile: %s" % (term, error))
    if not re.search(r"[a-z0-9]", term, re.I):
        errors.append("term %r: needs a letter or digit for its anchor" % term)
    text = term + " " + meaning
    for pattern in COINED:
        found = re.search(pattern, text, re.I)
        if found:
            errors.append("term %r: our own term, use a standard one: %r" % (term, found.group(0)))
    found = re.search(NAMES, text, re.I)
    if found:
        errors.append("term %r: name wording is on hold: %r" % (term, found.group(0)))
    for pattern in NEW_PAGE_BANNED:
        found = re.search(pattern, text, re.I)
        if found:
            errors.append("term %r: banned wording: %r" % (term, found.group(0)))
    if not meaning:
        return errors
    if re.search(r"[<>]", meaning):
        errors.append("term %r: definition is plain text, no markup" % term)
    found = re.search(UNMEASURED, meaning, re.I)
    if found:
        errors.append("term %r: unmeasured word %r, give the number or the condition" % (term, found.group(0)))
    if len(re.split(r"(?<=[.!?])\s+", meaning.strip())) > 2:
        errors.append("term %r: definition runs past two sentences" % term)
    errors += ["term %r: %s" % (term, e) for e in
               check_voice('<p class="answer">%s</p>' % html.escape(meaning))]
    return errors


def term_anchor(term):
    return re.sub(r"[^a-z0-9]+", "-", term.lower()).strip("-")


# ---------------------------------------------------------------- rendering

def description_of(fragment):
    answer = re.search(r'(?s)<p class="answer">(.*?)</p>', fragment)
    inline = re.sub(r"<[^>]+>", "", answer.group(1)) if answer else ""
    text = re.sub(r"\s+", " ", html.unescape(inline)).strip()
    if len(text) <= 160:
        return text
    return text[:157].rsplit(" ", 1)[0].rstrip(",;:") + "..."


def faq_of(fragment):
    return [(prose(q), prose(a)) for q, a in
            re.findall(r'(?s)<div class="ep">\s*<h3>(.*?\?)</h3>\s*<p class="sub">(.*?)</p>', fragment)]


def json_ld(data):
    return '<script type="application/ld+json">\n%s\n</script>' % json.dumps(
        data, ensure_ascii=False).replace("<", "\\u003c")


def shell_page(root, title, description, path, body, extra_head=""):
    docs = read(root / "pages" / "docs.html")
    style = re.search(r"(?s)<style>.*?</style>", docs).group(0)
    e = lambda s: html.escape(s, quote=True)
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{title} — xete</title>
<meta name="description" content="{description}">
<link rel="canonical" href="{url}">
<meta property="og:type" content="article">
<meta property="og:site_name" content="xete">
<meta property="og:title" content="{title} — xete">
<meta property="og:description" content="{description}">
<meta property="og:url" content="{url}">
<meta name="theme-color" content="#06070b">
{extra}
{style}
</head>
<body>
<div class="stars"></div>
<div class="wrap">
  <div class="bar rise d1"><a class="brand" href="/home" style="text-decoration:none;color:inherit">xete</a><span class="sp"></span><a href="/developers">Developers</a><a href="/login">Log in</a><a class="reg" href="/register">Register</a></div>
  <p class="rise d1" style="text-align:center;margin-top:10px;font-size:13px"><a href="/people" style="color:#8aa0ff">For people</a> · <a href="/developers" style="color:#8aa0ff">For developers</a> · <a href="/for-agents" style="color:#8aa0ff">For agents</a> · <a href="/enterprise" style="color:#8aa0ff">For enterprise</a> · <a href="/contact" style="color:#8aa0ff">Contact</a></p>

{body}

  <div class="doors rise d4">
    <a href="/how-it-works">How it works</a><a href="/aliases">Names</a><a href="/about">About</a><a href="/help">Help</a><a href="/trust">Trust</a><a href="/contact">Contact</a>{footer}
  </div>
</div>
<script src="/js/nav-auth.js" defer></script>
</body>
</html>
""".format(title=e(title), description=e(description), url=SITE + path, extra=extra_head,
           style=style, body=body, footer=FOOTER_LINKS)


def render_guide(root, entry, fragment, published):
    path = "/guides/%s" % entry["slug"]
    description = description_of(fragment)
    ld = [json_ld({"@context": "https://schema.org", "@type": "TechArticle",
                   "headline": entry["title"], "description": description,
                   "inLanguage": "en", "url": SITE + path,
                   "datePublished": entry.get("published_on"),
                   "publisher": {"@type": "Organization", "name": "xete", "url": SITE}}),
          json_ld({"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
              {"@type": "ListItem", "position": 1, "name": "Guides", "item": SITE + "/guides"},
              {"@type": "ListItem", "position": 2, "name": entry["title"], "item": SITE + path}]})]
    faq = faq_of(fragment)
    if faq:
        ld.append(json_ld({"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}}
            for q, a in faq]}))
    others = [p for p in published if p["slug"] != entry["slug"]]
    others.sort(key=lambda p: p["category"] != entry["category"])
    related = "".join('<a href="/guides/%s">%s</a>' % (p["slug"], html.escape(p["title"]))
                      for p in others[:3])
    answer = re.search(r'(?s)<p class="answer">(.*?)</p>', fragment)
    rest = fragment.replace(answer.group(0), "", 1) if answer else fragment
    live = {p["slug"] for p in published}
    rest = re.sub(r'(?s)<a href="/guides/([^"#]+)[^"]*">(.*?)</a>',
                  lambda m: m.group(0) if m.group(1) in live else m.group(2), rest)
    body = """  <div class="hero">
    <h1 class="rise d2">{title}</h1>
    <p class="intro rise d3">{answer}</p>
    <div class="meta rise d3">guide · {category}</div>
  </div>

  <article class="rise d4">
{rest}
  <div class="toc"><a href="/guides">All guides</a>{related}<a href="/developers">Developers</a><a href="/docs">HTTP API</a></div>
  </article>""".format(title=html.escape(entry["title"]),
                       answer=answer.group(1).strip() if answer else "",
                       category=html.escape(entry["category"]), rest=rest.strip(), related=related)
    return shell_page(root, entry["title"], description, path, body, "\n".join(ld))


def render_hub(root, published, fragments):
    categories = {}
    for entry in published:
        categories.setdefault(entry["category"], []).append(entry)
    anchor = lambda c: re.sub(r"[^a-z0-9]+", "-", c.lower()).strip("-")
    toc = "".join('<a href="#%s">%s</a>' % (anchor(c), html.escape(c)) for c in categories)
    sections = []
    for category, entries in categories.items():
        cards = "\n".join(
            '    <div class="ep"><h3><a href="/guides/%s" style="color:inherit;text-decoration:none">%s</a></h3><p class="sub">%s</p></div>'
            % (p["slug"], html.escape(p["title"]), html.escape(description_of(fragments[p["slug"]])))
            for p in entries)
        sections.append('  <section class="rise d4" id="%s">\n    <h2>%s</h2>\n%s\n  </section>'
                        % (anchor(category), html.escape(category), cards))
    description = ("Engineering guides to agent identity, encrypted agent messaging "
                   "and non-custodial Solana settlement.")
    body = """  <div class="hero">
    <h1 class="rise d2">Guides.</h1>
    <p class="intro rise d3">Working notes for people who build agents that talk and pay. Each one names the real tools and shows how to use them.</p>
  </div>

  <div class="toc rise d3">{toc}</div>

{sections}""".format(toc=toc, sections="\n\n".join(sections))
    ld = json_ld({"@context": "https://schema.org", "@type": "CollectionPage", "name": "xete guides",
                  "url": SITE + "/guides", "hasPart": [
                      {"@type": "TechArticle", "headline": p["title"],
                       "url": "%s/guides/%s" % (SITE, p["slug"])} for p in published]})
    return shell_page(root, "Guides", description, "/guides", body, ld)


def page_name(markup):
    """A page's own title, falling back to its first heading, without the site suffix."""
    found = re.search(r"(?s)<title>(.*?)</title>", markup) or re.search(r"(?s)<h1[^>]*>(.*?)</h1>", markup)
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", found.group(1)))).strip()
    head, _, tail = re.sub(r"\s+—\s+xete$", "", text).partition(" — ")
    if head.lower() == "xete":
        return "Home"
    return head if len(head) > 2 or not tail else tail[0].upper() + tail[1:]


def page_text(markup):
    """What a page says, without its head, scripts and navigation."""
    return prose(re.sub(r'(?s)<head>.*?</head>|<script\b.*?</script>|<div class="(?:bar|doors|toc)\b[^>]*>.*?</div>',
                        " ", markup))


def with_footer_links(markup):
    """Add Contents and Glossary beside the footer links a page already has; a second run changes nothing."""
    for pattern, links in FOOTERS:
        if re.search(pattern, markup):
            return re.sub(pattern, lambda m: m.group(0) if 'href="/contents"' in m.group(1)
                          else m.group(1) + links + m.group(2), markup, count=1)
    return markup


def index_entries(terms, pages):
    """(term, [(name, path)], definition) for each term a page covers or that has a definition."""
    entries = []
    for item in terms:
        pattern = item.get("match") or r"(?<!\w)" + re.escape(item["term"]) + r"(?!\w)"
        rx = re.compile(pattern, 0 if item.get("cs") else re.I)
        hits = []
        for page in pages:
            if page["path"] in (CONTENTS_PATH, GLOSSARY_PATH, "/guides"):
                continue
            mentions = len(rx.findall(page["text"]))
            in_name = bool(rx.search(page["name"]))
            if in_name or mentions >= INDEX_MIN_MENTIONS:
                hits.append((not in_name, -mentions, page["name"], page["path"]))
        if hits or item.get("def"):
            entries.append((item["term"], [(name, path) for _, _, name, path in sorted(hits)[:INDEX_MAX]],
                            item.get("def", "")))
    return sorted(entries, key=lambda entry: entry[0].lower())


def page_links(pages):
    link = '<li><a href="%s" style="color:#8aa0ff;text-decoration:none">%s</a></li>'
    return '<ul class="params">\n%s\n    </ul>' % "\n".join(
        "      " + link % (path, html.escape(name)) for name, path in pages)


def render_contents(root, pages):
    guides = [p for p in pages if p["path"].startswith("/guides/")]
    main = [p for p in pages if p not in guides and p["path"] != CONTENTS_PATH]
    sections = ['  <section class="rise d4" id="main-pages">\n    <h2>Main pages</h2>\n    <div class="ep">%s</div>\n  </section>'
                % page_links([(p["name"], p["path"]) for p in main])]
    categories = {}
    for page in guides:
        categories.setdefault(page["category"], []).append(page)
    if categories:
        cards = "\n".join('    <div class="ep"><h3>%s</h3>%s</div>' % (
            html.escape(category), page_links([(p["name"], p["path"]) for p in group]))
            for category, group in categories.items())
        sections.append('  <section class="rise d4" id="guides">\n    <h2>Guides</h2>\n%s\n  </section>' % cards)
    body = """  <div class="hero">
    <h1 class="rise d2">Contents.</h1>
    <p class="intro rise d3">The pages of xete.net in one list: the main pages, then the guides by topic.</p>
  </div>

  <div class="toc rise d3"><a href="/glossary">Glossary and index</a><a href="/guides">Guides</a><a href="/sitemap.xml">sitemap.xml</a><a href="/llms.txt">llms.txt</a></div>

%s""" % "\n\n".join(sections)
    return shell_page(root, CONTENTS_NAME, "The pages of xete.net in one list: the main pages and the guides, "
                      "grouped by topic.", CONTENTS_PATH, body)


def render_glossary(root, entries):
    letters, defined = {}, []
    for term, links, meaning in entries:
        first = re.search(r"[a-z0-9]", term, re.I).group(0).upper()
        anchor = term_anchor(term)
        piece = '    <div class="ep" id="%s"><h3>%s</h3>' % (anchor, html.escape(term))
        if meaning:
            piece += '\n      <p class="sub">%s</p>' % html.escape(meaning)
            defined.append({"@type": "DefinedTerm", "name": term, "description": meaning,
                            "url": "%s%s#%s" % (SITE, GLOSSARY_PATH, anchor)})
        if links:
            piece += "\n    " + page_links(links)
        letters.setdefault(first if first.isalpha() else "0-9", []).append((anchor, piece + "</div>"))
    repeated = sorted(a for a, n in Counter(a for group in letters.values() for a, _ in group).items() if n > 1)
    if repeated:
        raise GateError("glossary anchors repeat: %s" % ", ".join(repeated))
    jump = "".join('<a href="#letter-%s">%s</a>' % (l.lower(), l) for l in letters)
    sections = "\n\n".join('  <section class="rise d4" id="letter-%s">\n    <h2>%s</h2>\n%s\n  </section>'
                           % (l.lower(), l, "\n".join(piece for _, piece in group))
                           for l, group in letters.items())
    body = """  <div class="hero">
    <h1 class="rise d2">Glossary and index.</h1>
    <p class="intro rise d3">Terms used across xete.net, A to Z, with the pages that cover each one.</p>
  </div>

  <div class="toc rise d3">{jump}</div>
  <div class="toc rise d3"><a href="/contents">Contents</a><a href="/guides">Guides</a><a href="/sitemap.xml">sitemap.xml</a><a href="/llms.txt">llms.txt</a></div>

{sections}""".format(jump=jump, sections=sections)
    ld = json_ld({"@context": "https://schema.org", "@type": "DefinedTermSet", "name": "xete glossary",
                  "url": SITE + GLOSSARY_PATH, "hasDefinedTerm": defined})
    return shell_page(root, GLOSSARY_NAME, "An A to Z glossary of the terms xete's pages use, with the tools and "
                      "protocols they cover and the pages that cover each one.", GLOSSARY_PATH, body, ld)


def with_sitemap(text, published):
    text = re.sub(r"[ \t]*<url><loc>%s/(?:guides|contents|glossary)[^\n]*\n" % re.escape(SITE), "", text)
    if not published:
        return text
    newest = max(p["published_on"] for p in published)
    rows = ["  <url><loc>%s%s</loc><lastmod>%s</lastmod><priority>0.5</priority></url>\n" % (SITE, path, newest)
            for path in (CONTENTS_PATH, GLOSSARY_PATH)]
    rows += ["  <url><loc>%s/guides</loc><lastmod>%s</lastmod><priority>0.8</priority></url>\n" % (SITE, newest)]
    rows +=["  <url><loc>%s/guides/%s</loc><lastmod>%s</lastmod><priority>0.7</priority></url>\n"
             % (SITE, p["slug"], p["published_on"]) for p in published]
    return text.replace("</urlset>", "".join(rows) + "</urlset>")


def with_llms(text, published):
    text = re.sub(LLMS_SECTIONS, "", text)
    if not published:
        return text
    section = "## Guides\nIndex: %s/guides\n%s\n\n" % (SITE, "\n".join(
        "- %s: %s/guides/%s" % (p["title"], SITE, p["slug"]) for p in published))
    section += "## Site index\n- %s: %s%s\n- %s: %s%s\n\n" % (
        CONTENTS_NAME, SITE, CONTENTS_PATH, GLOSSARY_NAME, SITE, GLOSSARY_PATH)
    if "\n## Links\n" in text:
        return text.replace("\n## Links\n", "\n" + section + "## Links\n", 1)
    return text.rstrip("\n") + "\n\n" + section.rstrip("\n") + "\n"


def with_routes(text, published):
    lines = [l for l in text.split("\n") if l and not re.match(r"/(guides(/| )|contents |glossary )", l)]
    if published:
        lines.append("/contents pages/contents.html")
        lines.append("/glossary pages/glossary.html")
        lines.append("/guides pages/guides.html")
        lines += ["/guides/%s pages/guides/%s.html" % (p["slug"], p["slug"]) for p in published]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- queue and gates

class Site:
    def __init__(self, root):
        self.root = Path(root)
        self.scripts = self.root / "scripts"
        self.queue_path = self.scripts / "xete_topics_queue.json"
        self.queue = json.loads(read(self.queue_path))
        self.facts = json.loads(read(self.scripts / "xete_facts.json"))

    def fragment_path(self, slug):
        return self.scripts / "guides" / ("%s.html" % slug)

    def fragments(self):
        return {p["slug"]: read(self.fragment_path(p["slug"])) for p in self.queue
                if self.fragment_path(p["slug"]).exists()}

    def existing_pages(self):
        """Every hand-written page, to compare new prose against."""
        docs = {}
        for path in sorted((self.root / "pages").glob("*.html")):
            if path.stem not in GENERATED:
                docs["pages/" + path.name] = prose(read(path))
        llms = self.root / "llms.txt"
        if llms.exists():
            docs["llms.txt"] = re.sub(LLMS_SECTIONS, "", read(llms))
        return docs

    def terms(self):
        return json.loads(read(self.scripts / TERMS_FILE))

    def check_terms(self):
        """Gate 6: every glossary entry follows the wording rules, and no two share an anchor."""
        if not (self.scripts / TERMS_FILE).exists():
            return ["scripts/%s is missing" % TERMS_FILE]
        terms = self.terms()
        if not isinstance(terms, list) or not all(isinstance(t, dict) for t in terms):
            return ["scripts/%s must be a list of objects" % TERMS_FILE]
        errors = [error for item in terms for error in check_term(item)]
        for anchor, count in Counter(term_anchor(t.get("term") or "") for t in terms).items():
            if count > 1 and anchor:
                errors.append("glossary anchor %r is used by %d terms" % (anchor, count))
        return errors

    def site_pages(self, files, published):
        """Every page in the new sitemap, in sitemap order, with its name, text and guide category."""
        routes = dict(line.split(" ", 1) for line in files["routes.txt"].split("\n") if line)
        category = {"/guides/" + p["slug"]: p["category"] for p in published}
        names = {CONTENTS_PATH: CONTENTS_NAME, GLOSSARY_PATH: GLOSSARY_NAME}
        pages = []
        for loc in re.findall(r"<loc>%s([^<]*)</loc>" % re.escape(SITE), files["sitemap.xml"]):
            path = loc or "/"
            if path in names:
                pages.append({"path": path, "name": names[path], "text": "", "category": ""})
                continue
            if path not in routes:
                raise GateError("sitemap lists %s, which has no line in routes.txt" % path)
            try:
                markup = files[routes[path]] if routes[path] in files else read(self.root / routes[path])
            except OSError as error:
                raise GateError("sitemap lists %s but %s cannot be read: %s" % (path, routes[path], error))
            pages.append({"path": path, "name": page_name(markup), "text": page_text(markup),
                          "category": category.get(path, "")})
        return pages

    def check_queue(self):
        """Gate 2: every topic is its own scenario."""
        errors = []
        for entry in self.queue:
            missing = [f for f in QUEUE_FIELDS if not entry.get(f)]
            if missing:
                errors.append("%s: missing %s" % (entry.get("slug"), ", ".join(missing)))
            if entry.get("status") not in STATUSES:
                errors.append("%s: status must be published or queued" % entry.get("slug"))
            if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", entry.get("slug", "")):
                errors.append("bad slug: %r" % entry.get("slug"))
            if entry.get("status") == "published" and entry.get("hold"):
                errors.append("%s: published while on hold: %s" % (entry["slug"], entry["hold"]))
        for field in ("slug", "title", "target_query"):
            for value, count in Counter(p.get(field) for p in self.queue).items():
                if count > 1:
                    errors.append("duplicate %s: %s" % (field, value))
        briefs = [(p.get("slug"), grams(p.get("scenario_brief", ""), 3)) for p in self.queue]
        for i, (slug, brief) in enumerate(briefs):
            for other, theirs in briefs[i + 1:]:
                if overlap(brief, theirs)[2] > 0.5:
                    errors.append("scenario briefs nearly identical: %s / %s" % (slug, other))
        return errors

    def check_guide(self, slug, fragments, corpus):
        if slug not in fragments:
            return ["no draft at scripts/guides/%s.html" % slug]
        fragment = fragments[slug]
        entry = next(p for p in self.queue if p["slug"] == slug)
        headline = "<h2>%s</h2>" % html.escape(entry["title"])
        errors = (check_identifiers(headline + fragment, self.facts) + check_voice(fragment)
                  + check_shape(entry, fragment))
        if re.search(r"<(html|head|body|style|script|link|img|iframe|h1)\b|\son[a-z]+=|style=", fragment):
            errors.append("draft uses markup the template owns (page tags, style, script, h1)")
        words = len(prose(fragment).split())
        if words < 350:
            errors.append("too thin: %d words of prose (minimum 350)" % words)
        new = grams(prose(fragment))
        others = dict(corpus)
        others.update({"guide:" + k: prose(v) for k, v in fragments.items() if k != slug})
        worst = max(((max(overlap(new, grams(text))), name) for name, text in others.items()),
                    default=(0.0, ""))
        if worst[0] > OVERLAP_LIMIT:
            errors.append("prose overlap %.0f%% with %s (limit 25%%)" % (worst[0] * 100, worst[1]))
        return errors

    def check(self, slugs):
        fragments, corpus = self.fragments(), self.existing_pages()
        report = {slug: self.check_guide(slug, fragments, corpus) for slug in slugs}
        return {k: v for k, v in report.items() if v}

    def outputs(self):
        """Every file a build writes. Raises before anything is written if a gate fails."""
        errors = self.check_queue() + self.check_terms()
        if errors:
            raise GateError("\n".join(errors))
        published = [p for p in self.queue if p["status"] == "published"]
        report = self.check([p["slug"] for p in published])
        for entry in published:
            if not entry.get("published_on"):
                report.setdefault(entry["slug"], []).append("published entry has no published_on date")
        if report:
            raise GateError("\n".join("%s: %s" % (s, e) for s, es in report.items() for e in es))
        fragments = self.fragments()
        files = {"pages/guides/%s.html" % p["slug"]:
                 render_guide(self.root, p, fragments[p["slug"]], published) for p in published}
        for path in sorted((self.root / "pages").glob("*.html")):
            if path.stem not in GENERATED:
                files["pages/" + path.name] = with_footer_links(path.read_bytes().decode("utf-8"))
        if published:
            files["pages/guides.html"] = render_hub(self.root, published, fragments)
        for name, update in (("sitemap.xml", with_sitemap), ("llms.txt", with_llms),
                             ("routes.txt", with_routes)):
            files[name] = update(read(self.root / name), published)
        if published:
            pages = self.site_pages(files, published)
            files["pages/contents.html"] = render_contents(self.root, pages)
            files["pages/glossary.html"] = render_glossary(self.root, index_entries(self.terms(), pages))
        return files

    def build(self):
        files = self.outputs()
        (self.root / "pages" / "guides").mkdir(exist_ok=True)
        for stale in (self.root / "pages" / "guides").glob("*.html"):
            if "pages/guides/" + stale.name not in files:
                stale.unlink()
        for name in GENERATED[1:] + ("guides",):
            if "pages/%s.html" % name not in files:
                (self.root / "pages" / ("%s.html" % name)).unlink(missing_ok=True)
        for name, content in files.items():
            target = self.root / name
            if not target.exists() or target.read_bytes().decode("utf-8") != content:
                with open(target, "w", encoding="utf-8", newline="") as handle:
                    handle.write(content)
        return files

    def save_queue(self):
        self.queue_path.write_text(json.dumps(self.queue, indent=2, ensure_ascii=False) + "\n",
                                   encoding="utf-8")

    def drip(self, count, today):
        fragments, corpus = self.fragments(), self.existing_pages()
        chosen, skipped = [], []
        for entry in self.queue:
            if len(chosen) == count:
                break
            if entry["status"] != "queued":
                continue
            problems = ["on hold: " + entry["hold"]] if entry.get("hold") else \
                self.check_guide(entry["slug"], fragments, corpus)
            if problems:
                skipped.append((entry["slug"], problems))
                continue
            entry["status"], entry["published_on"] = "published", today
            chosen.append(entry["slug"])
        if chosen:
            self.build()
            self.save_queue()
        return chosen, skipped


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--root", default=Path(__file__).resolve().parent.parent)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("build").add_argument("--mcp-src", help="fail if facts differ from this checkout")
    commands.add_parser("check").add_argument("slugs", nargs="*")
    commands.add_parser("drip").add_argument("count", type=int, choices=range(1, 6))
    commands.add_parser("facts").add_argument("mcp_dir")
    args = parser.parse_args(argv)

    if args.command == "facts":
        path = Path(args.root) / "scripts" / "xete_facts.json"
        facts = json.loads(read(path))
        facts.update(derive_facts(args.mcp_dir))
        path.write_text(json.dumps(facts, indent=2) + "\n", encoding="utf-8")
        print("facts: xete-mcp %s, %d tools, %d env vars" % (facts["version"], len(facts["tools"]), len(facts["env"])))
        return 0

    site = Site(args.root)
    try:
        if args.command == "build":
            if args.mcp_src:
                live = derive_facts(args.mcp_src)
                drift = [k for k in live if live[k] != site.facts[k]]
                if drift:
                    raise GateError("scripts/xete_facts.json is stale (%s); run `facts`" % ", ".join(drift))
            files = site.build()
            print("wrote %d files" % len(files))
        elif args.command == "check":
            slugs = args.slugs or [p["slug"] for p in site.queue]
            report = site.check(slugs)
            for slug, errors in report.items():
                for error in errors:
                    print("FAIL %s: %s" % (slug, error))
            queue_errors = site.check_queue()
            for error in queue_errors:
                print("FAIL queue: %s" % error)
            term_errors = site.check_terms()
            for error in term_errors:
                print("FAIL glossary: %s" % error)
            print("%d of %d guides pass" % (len(slugs) - len(report), len(slugs)))
            return 1 if report or queue_errors or term_errors else 0
        else:
            chosen, skipped = site.drip(args.count, datetime.date.today().isoformat())
            for slug, problems in skipped:
                print("skipped %s: %s" % (slug, "; ".join(problems)))
            print("published %d: %s" % (len(chosen), ", ".join(chosen)))
            return 0 if chosen else 1
    except GateError as error:
        print("GATE FAILED, nothing written:\n%s" % error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
