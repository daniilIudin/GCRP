"""Local name lookup. Search spellings never change catalogue identities or provenance."""
from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import re
import unicodedata

from .catalogue import normalized_name


# Map spelling variants only to designations already present in the catalogue.
# The full names and the source links are documented in docs/cluster_search.md.
FRIENDLY = {
    "NGC5139": ("Омега Центавра", "Omega Centauri", "Omega Cen", "ω Cen",
                "Омега Центавр", "Омега Кентавра", "Центавра", "Centauri"),
    "NGC104": ("47 Тукана", "47 Tucanae", "47 Tuc", "47 Тукан", "Тукана", "Tucanae"),
    "M13": ("Большое скопление Геркулеса", "Геркулес", "Геркулеса", "Hercules",
            "Hercules Globular Cluster", "Great Globular Cluster in Hercules",
            "Большое шаровое скопление в Геркулесе", "Шаровое скопление Геркулеса"),
}
FAMILIES = {
    "M": ("M", "М", "Мессье", "Мессие", "Messier", "Месье", "ь"),
    "NGC": ("NGC", "НГК", "НГЦ", "НГС", "ТПС", "NGС", "NГC"),
    "IC": ("IC", "ИК", "ИС"), "GCL": ("GCl", "ГКЛ"), "PAL": ("Pal", "Palomar", "Пал", "Паломар"),
    "ARP": ("Arp", "Арп"), "TERZAN": ("Terzan", "Терзан", "Терзана"),
    "RUPRECHT": ("Ruprecht","Рупрехт"), "LILLER": ("Liller","Лиллер"),
    "ESO": ("ESO", "ЕСО"), "FSR": ("FSR", "ФСР"), "BH": ("BH",),
}
NUMBERED = re.compile(r"(" + "|".join(FAMILIES) + r")(\d*)$")
CL_NAME = re.compile(r"(?:NAME\s+)?Cl\s+((?:Terzan|Pal|Arp|Ruprecht)\s*\d+)",re.I)
DIGITS = re.compile(r"\d+")
DISPLAY_ID = re.compile(r"(?:M|NGC|IC|PAL|ARP|TERZAN)\d+$")
TRANSLIT = str.maketrans(dict(zip("АБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ",
    ("A","B","V","G","D","E","ZH","Z","I","Y","K","L","M","N","O","P","R","S","T","U",
     "F","KH","TS","CH","SH","SHCH","","Y","","E","YU","YA"))))


def compact(text):
    text=unicodedata.normalize("NFKC",text.strip().upper().replace("№","")).replace("Ё","Е").replace("Ω","OMEGA")
    return "".join(c for c in text.removeprefix("NAME ") if c.isalnum())


PREFIXES={compact(spelling):key for key,group in FAMILIES.items() for spelling in group}
WORDS={compact(word):key for key,group in FRIENDLY.items() for word in group}
WORDS.update({"ОМЕГАCEN":"NGC5139","OMEGAЦЕНТАВРА":"NGC5139","OMEGAЦЕНТАВР":"NGC5139",
              "ОМЕГАЦЕН":"NGC5139","47ТУК":"NGC104"})


def query_key(text):
    """Keep identifiers intact. Do not turn an unrecognised nonempty query into '%'."""
    token=compact(text)
    if token.isascii() and token.isdigit():
        return token.lstrip("0") or "0"
    if token in WORDS and token not in {"ТУКАНА","TUCANAE","ЦЕНТАВРА","CENTAURI","ГЕРКУЛЕС","ГЕРКУЛЕСА","HERCULES"}:
        return WORDS[token]
    token=token.replace("МESSIER","MESSIER")
    numbered=re.fullmatch(r"([^0-9]+)([0-9]*)",token)
    if numbered and numbered[1] in PREFIXES:
        prefix=PREFIXES[numbered[1]]
        digits=numbered[2]
        return prefix+((digits.lstrip("0") or "0") if digits else "")
    if len(token)>=2 and token.isalpha():
        families={code for name,code in PREFIXES.items() if name.startswith(token)}
        if len(families)==1:
            return families.pop()
    translated=token.translate(TRANSLIT)
    if not translated.isascii():
        return ""
    return translated


def _variants(text):
    token=compact(text)
    key=query_key(text)
    if not key:
        return ()
    options=[key]
    if len(token)>=2 and not key.isdigit():
        options.extend(k for name,k in WORDS.items() if name.startswith(token))
    if key.isdigit():
        digits=key.lstrip("0") or "0"
        if digits=="47":
            options.append("47TUC")
        options.extend(prefix+digits for prefix in FAMILIES)
    return tuple(dict.fromkeys(options))


def _score(value,keys):
    """Exact identifiers, bare numbers, prefixes, then non-numeric fragments."""
    key=keys[0]
    if value==key:
        return 0
    if value in keys[1:]:
        return 1
    family=NUMBERED.fullmatch(value)
    if key.isdigit():
        if family and family[2].startswith(key):
            return 2
        if value.startswith(key) and key in DIGITS.findall(value) and not value.startswith(("2MASS","2MASX")):
            return 3
        return 4 if len(key)>=4 and key in DIGITS.findall(value) else None
    if NUMBERED.fullmatch(key):
        # M3 must never silently turn into e.g. M31-GC-... or a coordinate.
        return 2 if family and value.startswith(key) else None
    if value.startswith(key):
        return 2
    if len(key)>=3 and key in value:
        return 4
    return None


def _suggestions(text):
    """Suggest spellings, never edit the numeric part of an identifier."""
    token=compact(text)
    if len(token)<3 or len(token)>65:
        return ()
    digits=DIGITS.findall(token)
    choices={}
    def consider(word,target,display):
        if DIGITS.findall(word)!=digits or word==token:
            return
        if query_key(display)==query_key(text):
            return
        # Shared digits must not make unrelated catalogue families look similar.
        score=SequenceMatcher(None,DIGITS.sub("",token),DIGITS.sub("",word)).ratio()
        if len(word)>=3 and sorted(word)==sorted(token) and sum(a!=b for a,b in zip(word,token))==2:
            score=max(score,.9)
        if score>=.74 and score>choices.get(target,(0,None))[0]:
            choices[target]=(score,display)
    for key,words in FRIENDLY.items():
        for word in words:
            consider(compact(word),key,word)
    if len(digits)==1 and token.endswith(digits[0]):
        for key,words in FAMILIES.items():
            for word in words:
                consider(compact(word)+digits[0],key+digits[0],words[0]+" "+digits[0])
    return tuple(title for _,title in sorted(choices.values(),reverse=True)[:3])


@dataclass
class Matches:
    rows: list[dict]
    total: int
    suggestions: tuple[str,...]=()


def _filters(host,gaia_status,with_research):
    where=["c.status!='merged'"]
    params=[]
    if host:
        where.append("c.host_galaxy=?")
        params.append(host)
    if gaia_status:
        where.append("c.gaia_status=?")
        params.append(gaia_status)
    if with_research:
        where.append("EXISTS (SELECT 1 FROM research_runs r WHERE r.cluster_id=c.id)")
    return " AND ".join(where),params


def _candidates(db,keys,where,params):
    key=keys[0]
    # LIKE is ASCII case-insensitive, including older imports with lower-case keys.
    # Bound all SQL parameters. The compact query alphabet excludes % and _.
    if key.isdigit() and len(key)<4:
        pattern="%"+key+"%"
        extra=" AND length(normalized)<=10"
    else:
        pattern=key+"%" if NUMBERED.fullmatch(key) or len(key)<3 else "%"+key+"%"
        extra=""
    # A "Cl" prefix is optional for simple cluster designations. Keep
    # subobject numbers separate, e.g. Cl Pal 13 9 must never become Pal 139.
    cl_prefix=key.startswith(("TERZAN","PAL","ARP","RUPRECHT"))
    more=keys[1:] if not key.isdigit() else ()
    placeholders=",".join("?" for _ in more)
    alias_extra=f" OR a.normalized IN ({placeholders})" if more else ""
    if cl_prefix:
        alias_extra+=" OR a.normalized LIKE ?"
    # Include a primary designation even when a partial import omitted its alias.
    primary_pattern="%"+"%".join(key[:48])+"%"
    primary_extra=f" OR name_key(primary_name) IN ({placeholders})" if more else ""
    db.create_function("name_key",1,normalized_name,deterministic=True)
    sql=f"""WITH names AS (
        SELECT a.cluster_id,a.name,a.normalized FROM cluster_aliases a
        WHERE (a.normalized LIKE ?{extra}){alias_extra}
        UNION ALL
        SELECT id,primary_name,name_key(primary_name) FROM clusters
        WHERE (primary_name LIKE ?{primary_extra})
          AND NOT EXISTS (SELECT 1 FROM cluster_aliases a WHERE a.cluster_id=clusters.id
                          AND a.name=clusters.primary_name))
        SELECT c.id,c.primary_name,c.host_galaxy,c.status,n.name,n.normalized
        FROM names n JOIN clusters c ON c.id=n.cluster_id WHERE {where}"""
    cl_args=("CL"+key+"%",) if cl_prefix else ()
    for row in db.execute(sql,(pattern,*more,*cl_args,primary_pattern,*more,*params)):
        value=row["normalized"].upper()
        if cl_prefix or key.isdigit():
            simple=CL_NAME.fullmatch(row["name"].strip())
            if simple:
                value=normalized_name(simple[1])
        score=_score(value,keys)
        if score is None:
            continue
        direct=normalized_name(row["primary_name"])==value
        family=NUMBERED.fullmatch(value)
        number=family[2] if family else ""
        priority=1
        if key.isdigit():
            if value=="47TUC" or value==("NGC" if len(key)>=3 else "M")+key:
                priority=0
            elif value.startswith("GCL"):
                priority=2
        rank=(score,priority,value!=row["normalized"].upper(),
              row["host_galaxy"]!="Milky Way",row["status"]!="confirmed",
              len(number) if number else len(value),value,not direct,row["primary_name"],row["id"])
        yield rank,row["id"]," ".join(row["name"].split())


def useful_names(primary, aliases, match=""):
    """Keep the matched alias visible alongside familiar cross-identifiers."""
    keys={normalized_name(primary)}
    names={}
    for name in aliases:
        key=normalized_name(name)
        keys.add(key)
        if DISPLAY_ID.fullmatch(key):
            names[key]=" ".join(name.split())
    extra=[words[0] for key,words in FRIENDLY.items() if key in keys and words[0]!=primary]
    used={normalized_name(primary)}
    if match and normalized_name(match) not in used:
        extra.append(" ".join(match.lstrip("* ").split()))
        used.add(normalized_name(match))
    for key in sorted(names,key=lambda k:(not k.startswith(("NGC","M")),len(k),k)):
        if key not in used:
            extra.append(names[key])
    return list(dict.fromkeys(extra))[:3]


def _decorate(db,rows,matched):
    if not rows:
        return
    ids=[row["id"] for row in rows]
    args=",".join("?" for _ in ids)
    aliases={row["id"]:{normalized_name(row["primary_name"]):" ".join(row["primary_name"].split())} for row in rows}
    for cid,name,key in db.execute(f"SELECT cluster_id,name,normalized FROM cluster_aliases WHERE cluster_id IN ({args})",ids):
        aliases[cid].setdefault(key.upper()," ".join(name.split()))
    counts={}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_runs'").fetchone():
        counts=dict(db.execute(f"SELECT cluster_id,count(*) FROM research_runs WHERE cluster_id IN ({args}) GROUP BY cluster_id",ids))
    for row in rows:
        cid=row["id"]
        names=useful_names(row["primary_name"],aliases[cid].values(),matched.get(cid,""))
        row.update(search_aliases=names,research_count=counts.get(cid,0))


def find(db,term="",host=None,limit=100,offset=0,gaia_status=None,*,with_research=False,decorate=False,exact_only=False):
    if with_research and not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_runs'").fetchone():
        return Matches([],0)
    where,params=_filters(host,gaia_status,with_research)
    matched={}
    term=(term or "").strip()
    if not term:
        if exact_only:
            return Matches([],0)
        total=db.execute("SELECT count(*) FROM clusters c WHERE "+where,params).fetchone()[0]
        rows=[dict(r) for r in db.execute("SELECT c.* FROM clusters c WHERE "+where+
               " ORDER BY c.primary_name,c.id LIMIT ? OFFSET ?",(*params,limit,offset))]
    else:
        keys=_variants(term)
        if not keys or len(keys[0])>512:
            return Matches([],0)
        best={}
        for rank,cid,label in _candidates(db,keys,where,params):
            if cid not in best or rank<best[cid]:
                best[cid]=rank
                matched[cid]=label
        if exact_only:
            best={cid:rank for cid,rank in best.items() if rank[0]==0}
        if not best:
            suggestions=()
            if decorate and not exact_only:
                suggestions=tuple(word for word in _suggestions(term) if find(
                    db,word,host,limit=1,gaia_status=gaia_status,with_research=with_research,exact_only=True).total)
            return Matches([],0,suggestions)
        cutoff=min(r[0] for r in best.values())
        # Exact hits suppress accidental substring matches. Keep all ties.
        selected=[cid for cid,r in best.items() if r[0]==cutoff or cutoff>=2 and r[0]<=3]
        selected.sort(key=best.__getitem__)
        total=len(selected)
        ids=selected[offset:offset+limit] if limit>=0 else selected[offset:]
        records={}
        for start in range(0,len(ids),500):
            chunk=ids[start:start+500]
            marks=",".join("?" for _ in chunk)
            records.update((r["id"],dict(r)) for r in db.execute(f"SELECT * FROM clusters WHERE id IN ({marks})",chunk))
        rows=[records[cid] for cid in ids]
        if decorate:
            for row in rows:
                row["search_exact"]=best[row["id"]][0]==0
    if decorate:
        for start in range(0,len(rows),500):
            _decorate(db,rows[start:start+500],matched)
    return Matches(rows,total)
