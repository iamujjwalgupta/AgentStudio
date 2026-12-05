"""Builds the agent library from the use-case sheet and the approved process groups.

  python -I build.py <records.json> <groups.json> <out library.json> [--scores scores.npz] [--approved YYYY-MM-DD]

records.json  every row of "Final Use Case Details" (extract.mjs)
groups.json   {"<process name>": [S.No, ...]} for rows that are one process
              regardless of client, system or channel; any row not listed is
              its own agent
scores.npz    optional pairwise similarities ("total"), used only to pick the
              most typical row of a group to lead its instructions

Nothing is dropped. Every column of every row is kept in the agent's catalog:
each distinct value once, tagged with the rows (S.No) that hold it, list-style
cells split into items, and the rows themselves verbatim. The script checks
this for every row before writing.
"""
import json, re, sys, unicodedata
from collections import Counter, OrderedDict

argv = sys.argv[1:]
opt = lambda n: argv[argv.index(n) + 1] if n in argv else None
pos = [a for i, a in enumerate(argv) if not a.startswith("--") and (i == 0 or not argv[i - 1].startswith("--"))]
src, groups_path, out = pos[:3]
approved = opt("--approved") or ""

data = json.load(open(src, encoding="utf-8"))
head, recs = data["head"], data["recs"]
SNO = "S.No."
by_sno = {int(r[SNO]): r for r in recs}
groups_in = json.load(open(groups_path, encoding="utf-8"))

score = None
if opt("--scores"):
    import numpy as np
    score = np.load(opt("--scores"))["total"]
    index = {int(r[SNO]): i for i, r in enumerate(recs)}

# ---- columns: every one, in sheet order ------------------------------------------
COLUMNS = [
    ("S.No.", "sNo", "id"),
    ("Company Name (logo)", "company", "text"),
    ("Client Alias Name", "clientAlias", "text"),
    ("Industry/Sector", "industry", "text"),
    ("Main Function", "mainFunction", "text"),
    ("Value Chain", "valueChain", "text"),
    ("Sub Function", "subFunction", "text"),
    ("User Persona", "persona", "text"),
    ("Use Case Name", "useCaseName", "text"),
    ("Agent ID", "agentId", "text"),
    ("Challenges", "challenges", "bullets"),
    ("Process Overview", "processOverview", "text"),
    ("One-liner Process Overview", "oneLiner", "text"),
    ("Solution Details", "solutionDetails", "bullets"),
    ("AI Interventions", "aiInterventions", "bullets"),
    ("AI Solution Details**", "aiSolutionDetails", "bullets"),
    ("Solution Steps basis Data Processing, Automation, AI , HITL or Manual", "solutionSteps", "bullets"),
    ("Process Impact - RPA", "processImpactRpa", "text"),
    ("Business Impact/ Benefits", "businessImpact", "text"),
    ("Process Impact-AI", "processImpactAi", "text"),
    ("Benefits/Business Impact (pls mention - quantifiable benefits in FTE/% etc. if available)", "benefits", "bullets"),
    ("Quantified benefits", "quantifiedBenefits", "lines"),
    ("Archetype", "archetype", "text"),
    ("Technology", "technology", "text"),
    ("Tech Stack", "techStack", "text"),
    ("Autonomous/Human in Loop/Manual- Categorize steps", "autonomy", "text"),
    ("Data Sensitivity", "dataSensitivity", "text"),
    ("Platform Integrations", "platformIntegrations", "list"),
    ("Themes", "themes", "list"),
    ("Status (Prod / Dev / Access / Geq gathering)", "status", "text"),
    ("AI AGENT FEATURES", "aiAgentFeatures", "bullets"),
]
norm_head = lambda h: re.sub(r"\s+", " ", h).strip()
heads = {norm_head(h): h for h in head}
missing = [c for c, _, _ in COLUMNS if norm_head(c) not in heads]
extra = [h for h in head if norm_head(h) not in {norm_head(c) for c, _, _ in COLUMNS}]
if missing or extra:
    sys.exit(f"The sheet's columns changed. Missing: {missing}. Not mapped: {extra}")
COL = [(heads[norm_head(c)], k, kind) for c, k, kind in COLUMNS]
H = {k: h for h, k, _ in COL}
LABEL = {k: norm_head(c).replace("**", "").replace(" (logo)", "") for c, k, _ in COLUMNS}
LABEL.update({
    "benefits": "Benefits / Business Impact",
    "solutionSteps": "Solution Steps (Data Processing, Automation, AI, HITL or Manual)",
    "autonomy": "Autonomous / Human in Loop / Manual",
    "status": "Status (Prod / Dev / Access / Req gathering)",
    "aiAgentFeatures": "AI Agent Features",
})

def cell(r, k):
    v = r.get(H[k], "")
    return "" if v is None else str(v).strip()

BULLET = re.compile(r"^\s*(?:[•●▪◦‣\-–*]|\d+[.)])\s*")
def items(text, kind):
    if not text:
        return []
    if kind == "list":
        parts = re.split(r"\s*[;,]\s*", text)
    elif kind in ("bullets", "lines"):
        parts = [BULLET.sub("", ln) for ln in text.split("\n")]
    else:
        parts = [text]
    return [p.strip() for p in parts if p.strip()]

def key(s):
    s = unicodedata.normalize("NFKC", s).lower()
    return re.sub(r"\s+", " ", re.sub(r"[^\w%]+", " ", s)).strip()

# Values the Brief lists hold once: spelling variants map to one form.
CANON = {"dept en7b": "Dept-EN7B", "invoice processing": "Invoice Processing"}
canon = lambda v: CANON.get(key(v).replace("-", " "), CANON.get(key(v), v.strip()))

ARCHETYPE_RUNS = {
    "Pattern Identifiers": "sentinel", "Predictive Algorithms": "analyst", "Digital Assistants": "analyst",
    "Conversational Agents": "analyst", "Information Extractors": "analyst", "Content Generators": "author",
    "Code Generator": "author", "Process Automation": "operator",
}
DOMAIN_CODE = {
    "Finance & Accounting": "FIN", "Tax": "TAX", "Procurement": "PRC", "Supply Chain & Logistics": "SCL",
    "Information Technology & Digital": "ITD", "Risk, Compliance & Legal": "RCL", "Human Resources": "HRM",
    "Customer Service & Service Operations": "CSO", "Quality Assurance": "QAS", "Manufacturing & Operations": "MFG",
    "Engineering & Product Development": "ENG", "Corporate Strategy & Reporting": "CSR", "Network Operations": "NWO",
    "Sales & Commercial": "SLS", "Retail & E-Commerce": "RTL", "Corporate Services & Administration": "CSA",
    "Investment Management / Fund Operations": "INV",
}
LOGO = {
    "havells india limited": "havells", "kpmg international services limited": "kpmg", "kpmg india": "kpmg",
    "carrier": "carrier", "bank of baroda": "bank-of-baroda", "maruti suzuki india limited": "maruti-suzuki",
    "bharti airtel limited": "bharti-airtel", "jsw": "jsw", "sony pictures network india": "sony-pictures-networks",
    "brookfield renewable india private limited": "brookfield", "arka fincap limited": "arka-fincap", "z47": "z47",
    "zee entertainment": "zee", "spencer retail limited": "spencers",
}
logo_for = lambda name: f"/logos/companies/{LOGO[key(name)]}.svg" if key(name) in LOGO else None

ACRONYMS = {"brs", "gst", "ftir", "sku", "bom", "mis", "rfq", "rfp", "it", "aml", "otn", "mrtg", "kpi", "sap", "exim", "po", "sfp", "fd", "tds", "ar", "ap"}
SMALL = {"and", "or", "of", "to", "for", "from", "in", "on", "the", "a", "an", "by", "with"}
def title(name):
    name = re.sub(r"\s*\([^)]*\)", "", name).strip()
    words = name.split()
    out = []
    for i, w in enumerate(words):
        core = re.sub(r"[^\w]", "", w).lower()
        if core in ACRONYMS:
            out.append(w.upper())
        elif i and core in SMALL:
            out.append(w.lower())
        else:
            out.append(w[:1].upper() + w[1:])
    return " ".join(out).replace(" / ", " / ")

# ---- groups: the approved ones, and every other row on its own --------------------
listed = [n for v in groups_in.values() for n in v]
dupes = [n for n, c in Counter(listed).items() if c > 1]
unknown = [n for n in listed if n not in by_sno]
if dupes or unknown:
    sys.exit(f"Groups list rows twice {dupes} or rows that do not exist {unknown}")
groups = [(title(name), sorted(v), name) for name, v in groups_in.items()]
groups += [(cell(by_sno[n], "useCaseName"), [n], None) for n in sorted(set(by_sno) - set(listed))]
groups.sort(key=lambda g: g[1][0])

def medoid(snos):
    if score is None or len(snos) == 1:
        return snos[0]
    idx = [index[n] for n in snos]
    sub = score[np.ix_(idx, idx)]
    return snos[int(sub.sum(1).argmax())]

def merge_field(rows, k, kind):
    vals = OrderedDict()
    for r in rows:
        n = int(r[SNO])
        for it in items(cell(r, k), kind):
            kk = key(it)
            if not kk:
                continue
            v = vals.setdefault(kk, {"text": it, "from": []})
            if len(it) > len(v["text"]):
                v["text"] = it
            if n not in v["from"]:
                v["from"].append(n)
    return list(vals.values())

def ranked(rows, k, kind="text", canonical=False):
    """Distinct values of a column, most common first, then by first appearance."""
    c, first = Counter(), {}
    for i, r in enumerate(rows):
        for it in items(cell(r, k), kind):
            v = canon(it) if canonical else it
            c[v] += 1
            first.setdefault(v, i)
    return sorted(c, key=lambda v: (-c[v], first[v]))

TAGS = {"ai led": "AI-led", "manual": "manual", "data processing": "data processing",
        "process automation": "automation", "automation": "automation"}
STEP = re.compile(r"^(.*?)\s*[-–—:]\s*(AI[- ]Led|HITL(?:\s*\(Human in the Loop\))?|Human in (?:the )?Loop|Manual|Data Processing|Process Automation|Automation)\s*\.?$", re.I)
def instruction(t):
    m = STEP.match(t)
    if not m:
        return t if t.endswith(".") else t + "."
    what, tag = m.group(1).rstrip(". "), m.group(2).lower()
    if tag.startswith(("hitl", "human")):
        return f"{what}. Stop here and set out what a person must review and decide before the work goes further."
    how = TAGS[tag.replace("-", " ")]
    if how == "manual":
        return f"{what}. This is done by hand: say what the user needs to do or provide."
    return f"{what} ({how})."

seq = Counter()
names = Counter()
agents = []
for name, snos, group_key in groups:
    rows = [by_sno[n] for n in snos]
    lead = by_sno[medoid(snos)]
    fields = [{"key": k, "label": LABEL[k], "values": merge_field(rows, k, kind)} for _, k, kind in COL[1:]]
    F = {f["key"]: [v["text"] for v in f["values"]] for f in fields}

    companies = OrderedDict()
    for r in rows:
        co = companies.setdefault(cell(r, "company"), {"name": cell(r, "company"), "alias": [], "logo": logo_for(cell(r, "company")), "from": []})
        if cell(r, "clientAlias") and cell(r, "clientAlias") not in co["alias"]:
            co["alias"].append(cell(r, "clientAlias"))
        co["from"].append(int(r[SNO]))

    main_fn = ranked(rows, "mainFunction")[0]
    code = DOMAIN_CODE.get(main_fn, "GEN")
    seq[code] += 1
    agent_code = f"AGT-{code}-{seq[code]:03d}-01"

    purpose = cell(lead, "oneLiner")
    if len(rows) > 1:
        lead_name = cell(lead, "useCaseName")
        hit = re.search(re.escape(lead_name), purpose, re.I) or re.search(
            r"\b" + r"\W+".join(map(re.escape, re.sub(r"[^\w ]", " ", lead_name).split())) + r"\b", purpose, re.I)
        if hit:
            in_sentence = " ".join(w if re.sub(r"[^\w]", "", w).lower() in ACRONYMS else w.lower() for w in name.split())
            purpose = purpose[:hit.start()] + in_sentence + purpose[hit.end():]
        else:
            purpose = f"{name}: {purpose[0].lower()}{purpose[1:]}"

    names[name.lower()] += 1
    if names[name.lower()] > 1:
        name = f"{name} ({names[name.lower()]})"

    # The Brief keeps the most relevant value of each field: the one most of the
    # rows share. The others stay in the catalog, and the Brief offers them first.
    profile = {
        "personas": ranked(rows, "persona", canonical=True)[:1],
        "archetype": ranked(rows, "archetype")[0] if ranked(rows, "archetype") else "",
        "valueChains": ranked(rows, "valueChain", canonical=True)[:1],
        "industries": ranked(rows, "industry", canonical=True)[:1],
        "functions": ranked(rows, "mainFunction", canonical=True)[:1],
        "subFunctions": ranked(rows, "subFunction", canonical=True)[:1],
    }
    # The lead row's archetype decides a tie.
    arch_counts = Counter(cell(r, "archetype") for r in rows)
    top = max(arch_counts.values())
    if arch_counts[cell(lead, "archetype")] == top:
        profile["archetype"] = cell(lead, "archetype")
    behaviour = ARCHETYPE_RUNS.get(profile["archetype"], "analyst")
    domain = (f"{profile['industries'][0]} · {profile['valueChains'][0]}"
              + (f" ({profile['subFunctions'][0]})" if profile["subFunctions"] else ""))

    bullets = lambda k: "\n".join(f"- {t}" for t in F[k])
    joined = lambda k, sep=", ": sep.join(F[k])
    variants = ""
    if len(rows) > 1:
        parts = []
        for r in rows:
            if r is lead:
                continue
            steps = "\n".join(f"- {s}" for s in items(cell(r, "solutionSteps"), "bullets"))
            parts.append(f"### {cell(r, 'useCaseName')} ({cell(r, 'company')}, S.No {r[SNO]})\n{cell(r, 'oneLiner')}\n{steps}")
        variants = "\n\n".join(parts)
    sections = [
        ("What this agent does", purpose + (
            f"\n\nIt covers {len(rows)} variants of the same process: "
            + "; ".join(f"{cell(r, 'useCaseName')} ({cell(r, 'company')})" for r in rows) + "." if len(rows) > 1 else "")),
        ("How the process runs today", "\n\n".join(F["processOverview"])),
        ("Objectives", "\n".join(f"- {t}" for t in F["oneLiner"]) if len(F["oneLiner"]) > 1 else ""),
        ("Challenges it addresses", bullets("challenges")),
        ("Solution", bullets("solutionDetails")),
        ("AI interventions", bullets("aiInterventions")),
        ("AI solution", bullets("aiSolutionDetails")),
        ("Agent features", bullets("aiAgentFeatures")),
        ("Expected impact", "\n".join(
            [f"- Automation (RPA): {t}" for t in F["processImpactRpa"]]
            + [f"- Business: {t}" for t in F["businessImpact"]]
            + [f"- AI: {t}" for t in F["processImpactAi"]]
            + [f"- {t}" for t in F["benefits"]])),
        ("Quantified benefits", bullets("quantifiedBenefits")),
        ("Context", "\n".join(filter(None, [
            f"- Industry: {joined('industry')}",
            f"- Function: {joined('mainFunction')} › {joined('subFunction')} (value chain {joined('valueChain')})",
            f"- Users: {joined('persona', '; ')}",
            f"- Organisations: {joined('clientAlias', '; ')}",
            f"- Systems it works with: {joined('platformIntegrations')}" if F["platformIntegrations"] else "",
            f"- Value themes: {joined('themes')}",
            f"- Archetype: {joined('archetype')}",
            f"- Delivery: {joined('technology')}" + (f" on {joined('techStack', '; ')}" if F["techStack"] else ""),
            f"- Operating mode: {joined('autonomy')}",
            f"- Data sensitivity: {joined('dataSensitivity')}" if F["dataSensitivity"] else "",
            f"- Status: {joined('status')}" if F["status"] else "",
        ]))),
        ("How each other variant runs", variants),
    ]
    brief = "\n\n".join(f"## {t}\n{b}" for t, b in sections if b.strip())

    steps = [instruction(t) for t in items(cell(lead, "solutionSteps"), "bullets")] or \
            [t if t.endswith(".") else t + "." for t in items(cell(lead, "aiSolutionDetails"), "bullets")]
    if len(rows) > 1:
        # The run sees the steps, not the brief: say which variants they apply to.
        steps.append(
            "These steps apply in the same way to every variant this agent covers: "
            + "; ".join(sorted({cell(r, "useCaseName") for r in rows})) + ". Work out which one the source data is and name it in the report."
        )

    integrations = F["platformIntegrations"]
    hitl = any("human" in a.lower() for a in F["autonomy"])
    sensitive = any(a.lower() == "high" for a in F["dataSensitivity"])
    spec = {
        "name": name,
        "archetype": behaviour,
        "purpose": purpose,
        "brief": brief,
        "domain": domain,
        "profile": profile,
        "sources": [],
        "steps": steps,
        "tools": [{"id": "read_document", "gate": "auto"}, {"id": "write_file", "gate": "auto"}],
        "skills": [],
        "inputs": [
            {"key": "source_data", "label": "Source data", "type": "file", "required": True,
             "accept": ["csv", "excel", "pdf", "word", "text"],
             "hint": ("Exports or documents from " + ", ".join(integrations)) if integrations else "The records or documents to work on"},
            {"key": "scope", "label": "Scope", "type": "text", "required": False,
             "hint": "Period, entity, variant or anything else to narrow the work"},
        ],
        "output": {
            "format": "Markdown report",
            "instructions": (
                f"Write for {' / '.join(profile['personas'])}. Lead with the outcome, then the detail behind it. "
                "Cover: " + "; ".join(F["aiAgentFeatures"]) + ". "
                "Separate what was settled automatically from the exceptions that need a person, with the reason for each. "
                "Where the source data allows, measure the result against the expected benefits: "
                + "; ".join(F["quantifiedBenefits"]) + "."
            ),
        },
        "trigger": {"type": "manual"},
        "guardrails": {
            "maxSteps": 12, "requireCitations": True, "escalateOnAmbiguity": True, "stayInScope": True,
            "extra": " ".join(filter(None, [
                "Work only from the files provided and say plainly when something the process needs is missing.",
                "This process keeps a human in the loop: never present a decision as final; mark each one for review." if hitl else "",
                "The data is highly sensitive: quote no more personal or account detail than the finding needs." if sensitive else "",
                ("Themes to keep in view: " + joined("themes") + ".") if F["themes"] else "",
            ])),
            "dlpEnabled": sensitive, "redactCreditCards": True, "redactEmails": True,
            "redactCredentials": True, "redactPhoneNumbers": True, "rateLimitRpm": 60,
        },
        "swarm": {"enabled": False, "strategy": "router", "supervisorRole": "Triage & Delegate", "workers": []},
    }
    catalog = {
        "version": 1,
        "agentCode": agent_code,
        "sourceFile": data.get("file", ""),
        "sheet": "Final Use Case Details",
        "companies": list(companies.values()),
        "fields": fields,
        "sources": [{"sNo": int(r[SNO]), "company": cell(r, "company"), "useCase": cell(r, "useCaseName"),
                     "record": {norm_head(h): r.get(h, "") for h in head}} for r in rows],
        "merge": None if len(rows) == 1 else {
            "rule": f"Consolidated as one process, “{group_key}”: the same work regardless of client, system or channel"
                    + (f" (approved {approved})." if approved else "."),
            "approved": approved,
        },
    }
    agents.append({"spec": spec, "catalog": catalog})

# ---- checks ---------------------------------------------------------------------------
got = Counter(s["sNo"] for a in agents for s in a["catalog"]["sources"])
assert sorted(got) == sorted(by_sno) and max(got.values()) == 1, "a row is missing or in two agents"
for a in agents:
    for _, k, kind in COL[1:]:
        kept = {key(v["text"]) for v in next(f for f in a["catalog"]["fields"] if f["key"] == k)["values"]}
        for s in a["catalog"]["sources"]:
            for it in items(str(s["record"][norm_head(H[k])] or "").strip(), kind):
                assert key(it) in kept, f"lost {k} from S.No {s['sNo']}: {it}"
    assert a["spec"]["steps"] and all(x.strip() for x in a["spec"]["steps"]), a["spec"]["name"]
assert len({a["spec"]["name"].lower() for a in agents}) == len(agents), "two agents share a name"
assert len({a["catalog"]["agentCode"] for a in agents}) == len(agents)

# The Brief field lists: every distinct value of the six columns, spelling variants once.
OPTION_COLUMNS = {"persona": "persona", "archetype": "archetype", "value_chain": "valueChain",
                  "industry": "industry", "function": "mainFunction", "sub_function": "subFunction"}
options = {}
for field, k in OPTION_COLUMNS.items():
    seen = OrderedDict()
    for r in recs:
        v = canon(cell(r, k)) if cell(r, k) else ""
        if v and key(v) not in seen:
            seen[key(v)] = v
    options[field] = [{"value": v, **({"behaviour": ARCHETYPE_RUNS.get(v, "analyst")} if field == "archetype" else {})}
                      for v in sorted(seen.values(), key=str.lower)]
for a in agents:
    p = a["spec"]["profile"]
    for field, pk in [("persona", "personas"), ("value_chain", "valueChains"), ("industry", "industries"),
                      ("function", "functions"), ("sub_function", "subFunctions")]:
        listed = {key(o["value"]) for o in options[field]}
        assert all(key(v) in listed for v in p[pk]), (a["spec"]["name"], field)
    assert not p["archetype"] or key(p["archetype"]) in {key(o["value"]) for o in options["archetype"]}

json.dump({"options": options, "agents": agents}, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("Brief lists: " + ", ".join(f"{f} {len(v)}" for f, v in options.items()))
merged = [a for a in agents if len(a["catalog"]["sources"]) > 1]
print(f"{len(recs)} rows -> {len(agents)} agents ({len(merged)} consolidated from {sum(len(a['catalog']['sources']) for a in merged)} rows,"
      f" {len(agents) - len(merged)} from one row each); every row and every column value accounted for")
