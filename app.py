"""Medhaansh Transport Company - Voice LR (SSG Softech Solution).
Mic -> Whisper (Hindi) -> Claude (fields) -> editable form -> SQLite -> PDF."""
import io, json, re, sqlite3, difflib, datetime as dt
import pandas as pd
import re
import streamlit as st
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfgen import canvas

st.set_page_config(page_title="Medhaansh Voice LR", page_icon="🚚", layout="centered")
try:
    S = dict(st.secrets)
except Exception:
    S = {}
# Medhaansh Transport Company ki details (unki G.R. copy se). App ke "Company Details" se badal sakte hain.
DEFAULTS = {
    "COMPANY_NAME": "MEDHAANSH TRANSPORT COMPANY",
    "TAGLINE": "TRANSPORT CONTRACTOR AND COMMISSION AGENT",
    "COMPANY_ADDRESS": "Shop No. 02, Ashirwad Villa, khoda Ganesh Road, Shri Ganesh Colony, Namdev Chauraha, Kishangarh Ajmer, Rajasthan (08) - 305801",
    "GSTIN": "08BSYPK5327H1Z5", "MOBILES": "8764225238", "WA_TO": "918764225238",
    "BANK_HOLDER": "MEDHAANSH TRANSPORT COMPANY", "BANK_NAME": "STATE BANK OF INDIA", "BANK_AC": "45568823106",
    "BANK_BRANCH": "AJMER DIGGI CHOWK", "BANK_IFSC": "SBIN0031588",
    "LR_PREFIX": "00/{FY}/", "LR_START": "1", "BOOK_PREFIX": "MTC/BOOK/{FY}/", "BILL_PREFIX": "MTC/{FY}/", "BILL_START": "1",
    "LR_QR": "YES", "LR_COPY_MODE": "1",
}
HOME_STATE = "08"   # Rajasthan
WIDE = {"width": "stretch"}
import os
PW_ROW = "__APP_PASSWORD__"   # Supabase mein password ka hash isi naam ki row mein (LR list mein nahi dikhti)
DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lr.db")
SB_TABLE = str(S.get("SUPABASE_TABLE", "lr_medhaansh")).strip()   # har company ki apni table

# ---------- database ----------
def db():
    c = sqlite3.connect(DB)
    c.execute("create table if not exists parties(name text primary key)")
    c.execute("create table if not exists settings(k text primary key, v text)")
    c.execute("""create table if not exists lr(id integer primary key autoincrement,
        lr_no text, date text, consignor text, consignee text, frm text, to_ text,
        truck text, packages text, packing text, descr text, weight text, cweight text,
        ftype text, freight text, advance text, created text)""")
    have = [r[1] for r in c.execute("pragma table_info(lr)")]
    for col in ("rate", "stch", "gench", "value", "invoice", "items", "data", "updated"):
        if col not in have:
            c.execute(f"alter table lr add column {col} text")
    return c

def parties():
    with db() as c:
        return [r[0] for r in c.execute("select name from parties order by name")]

@st.cache_data(ttl=300, show_spinner=False)
def _cloud_cfg():
    """Online: Company Details Supabase mein bhi rehti hain, warna restart par mit jaati."""
    try:
        return json.loads(kv_get(CFG_KEY) or "{}") if _sb() else {}
    except Exception:
        return {}

CFG_KEY = "__COMPANY_DETAILS__"

def cfg(key, default=""):
    """Company Details mein jo save hai (khaali kiya ho to khaali hi), phir secrets.toml, phir Medhaansh ki default details."""
    cl = _cloud_cfg()
    if key in cl:
        return str(cl[key])
    with db() as c:
        r = c.execute("select v from settings where k=?", (key,)).fetchone()
    if r is not None and r[0] is not None:
        return str(r[0])
    return str(S.get(key) or DEFAULTS.get(key, default))

def cfg_save(vals):
    with db() as c:
        for k, v in vals.items():
            c.execute("insert or replace into settings values(?,?)", (k, v))
    if _sb():
        cur = json.loads(kv_get(CFG_KEY) or "{}"); cur.update(vals)
        kv_set(CFG_KEY, json.dumps(cur, ensure_ascii=False)); _cloud_cfg.clear()

def fy_of(day=None):
    """Financial year: 22-12-2026 -> 2026-27"""
    day = day or dt.date.today()
    y = day.year if day.month >= 4 else day.year - 1
    return f"{y}-{(y + 1) % 100:02d}"

def city_of(place):
    """'DELHI, DELHI - 110042' -> 'DELHI'"""
    return str(place or "").split(",")[0].strip()

def truck_key(t):
    """RJ 14-GL 7466 aur rj14gl7466 ek hi truck hai."""
    return re.sub(r"[^A-Za-z0-9]", "", str(t or "")).upper()

def lr_total(d):
    """Freight + Additional Charges - Discount"""
    return round(num(d.get("freight")) + num(d.get("addl")) - num(d.get("discount")), 2)

# ---------- LR storage (laptop: SQLite file | online: Supabase, taaki restart par LR na mitein) ----------
def _sb():
    u, k = str(S.get("SUPABASE_URL", "")).strip().rstrip("/"), str(S.get("SUPABASE_KEY", "")).strip()
    if not (u and k):
        return None
    h = {"apikey": k, "Content-Type": "application/json"}
    if not k.startswith("sb_"):   # purani (JWT) keys ko Authorization bhi chahiye; naye sb_secret_/sb_publishable_ keys ko nahi
        h["Authorization"] = "Bearer " + k
    return u, h

def storage_mode():
    return "Supabase (online, surakshit)" if _sb() else "Is computer ki file (lr.db)"

def _chk(r):
    if r.status_code >= 400:
        raise RuntimeError(f"Supabase {r.status_code}: {r.text[:300]}")

def lr_pack(d):
    o = {k: d.get(k, "") for k in KEYS + ["date", "ftype", "wunit", "cunit", "consignor_gst", "consignee_gst", "po_no", "rate", "runit", "gst_by", "ver"]}
    o["sign"] = bool(d.get("sign", True)); o["items"] = d.get("items") or []
    if d.get("bill"):
        o["bill"] = d["bill"]
    if d.get("billed_in"):   # ye LR kisi doosri LR ke bill mein juda hai
        o["billed_in"] = d["billed_in"]
    if d.get("no_lr"):       # bina LR ka bill (sirf invoice)
        o["no_lr"] = True
    return o

def _from_row(r):
    if r.get("data"):
        d = json.loads(r["data"])
    else:   # purane LR (jo naye format se pehle save hue)
        d = {k: r.get(k) or "" for k in KEYS + ["date", "ftype"]}
        d["frm"], d["to"] = r.get("frm") or "", r.get("to_") or ""
        d["items"] = json.loads(r["items"]) if r.get("items") else [{"packages": r.get("packages") or "", "packing": r.get("packing") or "", "descr": r.get("descr") or ""}]
        d["sign"] = True
    d.setdefault("wunit", "KG"); d.setdefault("cunit", "KG")
    for k in KEYS + ["date", "ftype"]:
        d.setdefault(k, "")
    d["packages"], d["packing"], d["descr"] = items_summary(d["items"])
    d["_updated"] = r.get("updated") or r.get("created") or ""
    return d

def _lr_all_raw():
    """Saare saved LR, sabse naya pehle."""
    sb = _sb()
    if sb:
        import requests
        got, off = [], 0
        while True:   # Supabase ek baar mein max 1000 row deta hai - saari LR ke liye page-page karke
            r = requests.get(sb[0] + f"/rest/v1/{SB_TABLE}?select=lr_no,data,updated&order=updated.desc,lr_no.asc&limit=1000&offset={off}", headers=sb[1], timeout=20)
            _chk(r)
            part = r.json(); got += part; off += len(part)
            if len(part) < 1000:
                break
        return [_from_row({"data": x["data"], "updated": x.get("updated")}) for x in got if not str(x.get("lr_no", "")).startswith("__")]
    with db() as c:
        c.row_factory = sqlite3.Row
        rows = [dict(x) for x in c.execute("select * from lr order by coalesce(updated, created) desc, id desc")]
    return [_from_row(x) for x in rows]

NOLR_PRE = "BINA-LR-"   # bina LR wale bill ki andar ki entry (LR list / register mein nahi dikhti)

def is_nolr(x):
    return bool((x or {}).get("no_lr")) or str((x or {}).get("lr_no", "")).startswith(NOLR_PRE)

def lr_show(no):
    """Bill / PDF par LR number; bina LR wale bill mein khaali."""
    return "" if str(no or "").startswith(NOLR_PRE) else str(no or "")

def lr_all(with_nolr=False):
    """Saare saved LR, sabse naya pehle. with_nolr=True: bina LR wale bill bhi."""
    out = _lr_all_raw()
    return out if with_nolr else [x for x in out if not is_nolr(x)]

def _norm_no(no):
    return str(no or "").strip().upper()

def lr_exists(no):
    n = _norm_no(no)
    return bool(n) and any(_norm_no(x["lr_no"]) == n for x in lr_all(True))

@st.cache_data(ttl=60, show_spinner=False)
def lr_numbers():
    """Live duplicate warning ke liye saved LR numbers (1 min cache, save par turant refresh)."""
    try:
        return {_norm_no(x["lr_no"]) for x in lr_all()}
    except Exception:
        return set()

def lr_get(no):
    """Ek saved LR (ya None)."""
    n = _norm_no(no)
    try:
        return next((x for x in lr_all(True) if _norm_no(x["lr_no"]) == n), None)
    except Exception:
        return None

def lr_save(d):
    """Naya LR jodta hai ya wahi LR number ho to usi ko update karta hai."""
    if "bill" not in d or "billed_in" not in d:   # LR edit karne par uska bill / bill ka link na mite
        old = lr_get(d.get("lr_no")) or {}
        d = dict(d)
        if "bill" not in d and old.get("bill"):
            d["bill"] = old["bill"]
        if "billed_in" not in d and old.get("billed_in"):
            d["billed_in"] = old["billed_in"]
    data = json.dumps(lr_pack(d), ensure_ascii=False)
    now = dt.datetime.now().isoformat(timespec="seconds")
    with db() as c:
        for p in (d["consignor"], d["consignee"]):
            c.execute("insert or ignore into parties values(?)", (p,))
    sb = _sb()
    if sb:
        import requests
        h = dict(sb[1]); h["Prefer"] = "resolution=merge-duplicates"
        r = requests.post(sb[0] + f"/rest/v1/{SB_TABLE}?on_conflict=lr_no", headers=h, timeout=20,
                          json={"lr_no": d["lr_no"], "data": data, "updated": dt.datetime.utcnow().isoformat(timespec="seconds") + "Z"})
        _chk(r)
        lr_numbers.clear()
        party_names.clear(); place_names.clear(); truck_names.clear()
        remember_gst(d)
        return
    cols = ["lr_no", "date", "consignor", "consignee", "frm", "to_", "truck", "packages", "packing", "descr",
            "weight", "cweight", "ftype", "freight", "advance", "value", "invoice"]
    vals = [wtxt(d, "weight") if c_ == "weight" else wtxt(d, "cweight") if c_ == "cweight" else d.get("to" if c_ == "to_" else c_, "") for c_ in cols]
    vals += [json.dumps(d.get("items") or [], ensure_ascii=False), data, now]
    with db() as c:
        row = c.execute("select id from lr where lr_no=?", (d["lr_no"],)).fetchone()
        if row:
            c.execute("update lr set " + ",".join(f"{x}=?" for x in cols + ["items", "data", "updated"]) + " where id=?", vals + [row[0]])
        else:
            c.execute(f"insert into lr({','.join(cols)},items,data,updated,created) values({','.join('?' * (len(cols) + 4))})", vals + [now])
    lr_numbers.clear()
    party_names.clear(); place_names.clear(); truck_names.clear()
    remember_gst(d)

def _next_no(prefix_key, start_key, width, used, day=None):
    """Prefix ({FY} = chalu financial year) wale numbers mein sabse bada + 1. Naye saal mein apne aap 001 se."""
    pre = cfg(prefix_key).replace("{FY}", fy_of(day)); up = _norm_no(pre)
    nums = [int(m.group(1)) for x in used if _norm_no(x).startswith(up) and (m := re.fullmatch(r"(\d+)", _norm_no(x)[len(up):]))]
    try:
        start = int(cfg(start_key) or 1) if start_key else 1
    except ValueError:
        start = 1
    first_fy = "{FY}" not in cfg(prefix_key) or not used or any(_norm_no(x).startswith(up) for x in used)
    n = max(nums) + 1 if nums else (start if first_fy else 1)
    return f"{pre}{max(n, 1):0{width}d}"

def next_lr_no(day=None):
    try:
        used = [x["lr_no"] for x in lr_all()]
    except Exception:
        used = []
    return _next_no("LR_PREFIX", "LR_START", 3, used, day)

def next_book_no(day=None):
    try:
        used = [x.get("book_no") for x in lr_all() if x.get("book_no")]
    except Exception:
        used = []
    return _next_no("BOOK_PREFIX", None, 5, used, day)

def match_party(name):
    if not name:
        return name
    p = list(dict.fromkeys([v.get("name", "") for v in bill_parties().values()] + parties()))
    low = {x.lower(): x for x in p}
    m = difflib.get_close_matches(name.lower(), list(low), n=1, cutoff=0.75)
    return low[m[0]] if m else name

# ---------- voice + AI ----------
# Model band ho jaaye (404) to agle model par apne aap chala jaata hai
GEM_MODELS = [m for m in [S.get("GEMINI_MODEL"), "gemini-3.5-flash-lite", "gemini-flash-latest"] if m]

@st.cache_resource
def _gem():
    # client ko cache mein sambhal ke rakhte hain, warna request ke beech band ho jaata hai
    from google import genai
    return genai.Client(api_key=S["GEMINI_API_KEY"])

def _gen(**kw):
    last = None
    for m in GEM_MODELS:
        try:
            return _gem().models.generate_content(model=m, **kw)
        except Exception as e:
            last = e
            if "404" in str(e) or "NOT_FOUND" in str(e):
                continue
            raise
    raise last

def transcribe(audio_bytes, mime="audio/wav", name="voice.wav"):
    if S.get("GEMINI_API_KEY"):
        from google.genai import types
        r = _gen(contents=[
            "Transcribe this Hindi/Hinglish/Marathi transport LR dictation exactly. "
            "Write names in English letters, numbers as digits. Return only the text.",
            types.Part.from_bytes(data=audio_bytes, mime_type=mime)])
        return r.text.strip()
    from openai import OpenAI
    cl = OpenAI(api_key=S["OPENAI_API_KEY"])
    r = cl.audio.transcriptions.create(
        model="whisper-1", file=(name, audio_bytes), language="hi",
        prompt="Transport LR bilty: from, to, consignor, consignee, packages, wooden box, "
               "weight kg, freight, TBB, To Pay, Paid, truck number, advance")
    return r.text

PROMPT = """Extract transport LR (consignment note / goods receipt) fields from the spoken text (Hindi/Hinglish/Marathi/English).
Return ONLY a JSON object with these keys; use "" if not said, never guess:
lr_no, date (YYYY-MM-DD or ""), consignor, consignor_addr (consignor's address), consignor_gst (consignor's GSTIN), consignee, consignee_addr (consignee's address), consignee_gst (consignee's GSTIN),
frm (from place, with state and pincode if said), to (to place, with state and pincode if said), delivery (delivery at, only if said separately), truck (uppercase, no spaces, e.g. RJ14GL7466),
items (LIST, one entry per different goods/item mentioned; each entry is an object with: packages (number), packing (e.g. wooden box, bori, drum), descr (goods name); example: "2 wooden box copper rod aur 5 bori chawal" gives two entries),
weight (actual weight, number exactly as said, do NOT convert), wunit (unit of actual weight: "KG", "MT" (ton/tonne/metric ton) or "Fixed" if the weight is said to be fixed; "" if not said),
cweight (charged weight, number exactly as said, only if said separately), cunit (unit of charged weight: "KG", "MT" or "Fixed"; "" if not said),
ftype (one of TBB, To Pay, Paid, or ""), freight (rupees number), addl (additional/extra charges, rupees number), discount (rupees number), advance (rupees number),
gst_by (who will pay the GST: Consignor, Consignee, Transporter or ""),
value (declared value of goods as said, text, e.g. "As per challan" or an amount), invoice (INVOICE NUMBER(S) / bill number as text, exactly as said, e.g. INV-2456; several invoices separated by comma),
ins_policy (insurance policy number), ins_date (insurance date), ins_amount (insurance amount), ins_company (insurance company).
If a weight has no unit said, leave its unit "". Write names in English letters. Text: """

def extract(text):
    if S.get("GEMINI_API_KEY"):
        from google.genai import types
        r = _gen(contents=PROMPT + text,
            config=types.GenerateContentConfig(response_mime_type="application/json"))
        raw = r.text
    else:
        import anthropic
        cl = anthropic.Anthropic(api_key=S["ANTHROPIC_API_KEY"])
        m = cl.messages.create(model=S.get("CLAUDE_MODEL", "claude-haiku-5-5"), max_tokens=500,
                               messages=[{"role": "user", "content": PROMPT + text}])
        raw = m.content[0].text
    raw = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.M).strip()
    return json.loads(raw)

# ---------- Party GST (ek baar daala to yaad rehta hai) ----------
GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")

def _pkey(name):
    return re.sub(r"\s+", " ", str(name or "")).strip().upper()

def _gkey(g):
    return re.sub(r"\s+", "", str(g or "")).upper()

def _mkey(name, gstin=""):
    """Party ki chaabi = naam + GSTIN. Ek hi company ki alag-alag state ki branch (alag GSTIN) alag party rehti hai."""
    return _pkey(name) + ("|" + _gkey(gstin) if _gkey(gstin) else "")

def party_find(name, gstin="", master=None):
    """Naam (aur GSTIN) se party. Sirf naam diya ho aur us naam ki ek se zyada branch hon to None (andaaza nahi lagate)."""
    if not _pkey(name):
        return None
    p = bill_parties() if master is None else master
    if _gkey(gstin):
        return p.get(_mkey(name, gstin))
    same = [v for v in p.values() if _pkey(v.get("name")) == _pkey(name)]
    return same[0] if len(same) == 1 else None

def remember_gst(d):
    """LR save hone par Consignor/Consignee ka GSTIN + address party list mein yaad rakho."""
    try:
        p = bill_parties(); changed = False
        for who in ("consignor", "consignee"):
            nm, g, ad = (str(d.get(who + s_, "") or "").strip() for s_ in ("", "_gst", "_addr"))
            changed |= _party_put(p, nm, ad, g)
        if changed:
            _party_write(p)
    except Exception:
        pass   # party yaad na rahe to bhi LR save ho jaana chahiye

def _party_put(p, name, addr="", gstin="", state="", tax=None):
    """Master dict mein party jodo/badlo. Khaali address/GSTIN se purani jaankari nahi mitti. True = kuch badla."""
    name, g = str(name or "").strip(), _gkey(gstin)
    if not name:
        return False
    if not g:
        hit = party_find(name, master=p)
        if hit is None and any(_pkey(v.get("name")) == _pkey(name) for v in p.values()):
            return False   # kai branch hain, kaunsi hai pata nahi
        g = _gkey((hit or {}).get("gstin"))
    key = _mkey(name, g)
    old = p.get(key)
    if old is None and g and _pkey(name) in p:   # pehle bina GSTIN ke saved thi - wahi poori ho gayi
        old = p.pop(_pkey(name))
    rec = dict(old or {"addr": "", "tax": "NONE", "state": ""})
    rec.update({"name": name, "gstin": g})
    if str(addr or "").strip():
        rec["addr"] = str(addr).strip()
    code = state_of(g)[0]
    rec["state"] = code if code in GST_STATES else (state or rec.get("state", ""))
    if tax is not None:
        rec["tax"] = tax
    if p.get(key) == rec:
        return False
    p[key] = rec
    return True

def _party_write(p):
    kv_set(PARTY_KEY, json.dumps(p, ensure_ascii=False))
    party_names.clear(); place_names.clear()

def _party_gst_cb(who):
    """Naam badla to saved GSTIN + address bhar do. Pichhli party ka GSTIN/address ho to hata do."""
    ss = st.session_state
    gk, ak = ("f_cnor_gst" if who == "consignor" else "f_cnee_gst"), f"f_{who}_addr"
    m = bill_parties()
    r = party_find(ss.get("f_" + who), master=m)
    cur, cad = _gkey(ss.get(gk)), str(ss.get(ak, "")).strip()
    if r:
        ss[gk] = r.get("gstin", ""); ss[ak] = r.get("addr", "") or ("" if any(cad == v.get("addr") for v in m.values()) else cad)
        return
    if cur and any(cur == v.get("gstin") for v in m.values()) and _mkey(ss.get("f_" + who), cur) not in m:
        ss[gk] = ""
        if any(cad == v.get("addr") for v in m.values()):
            ss[ak] = ""

@st.cache_data(ttl=60, show_spinner=False)
def party_names():
    """Dropdown ke liye {chaabi: dikhne wala naam}. Ek naam ki kai branch hon to state + GSTIN bhi dikhta hai."""
    m, out = bill_parties(), {}
    cnt = {}
    for v in m.values():
        cnt[_pkey(v.get("name"))] = cnt.get(_pkey(v.get("name")), 0) + 1
    for k, v in m.items():
        lab = v.get("name", k)
        if cnt[_pkey(lab)] > 1:
            lab += "  -  " + " ".join(x for x in (GST_STATES.get(v.get("state", ""), ""), v.get("gstin", "") or "(bina GSTIN)") if x)
        out[k] = lab
    try:
        for x in lr_all():
            for who in ("consignor", "consignee"):
                n = re.sub(r"\s+", " ", str(x.get(who) or "")).strip()
                if n and _pkey(n) not in cnt:
                    cnt[_pkey(n)] = 1; out[_pkey(n)] = n
    except Exception:
        pass
    return dict(sorted(out.items(), key=lambda t: t[1].upper()))

def _uniq_vals(*keys, norm=_pkey):
    seen = {}
    try:
        for x in lr_all():
            for k in keys:
                n = re.sub(r"\s+", " ", str(x.get(k) or "")).strip()
                if n and norm(n) not in seen:
                    seen[norm(n)] = n
    except Exception:
        pass
    return sorted(seen.values(), key=str.upper)

@st.cache_data(ttl=60, show_spinner=False)
def place_names():
    """From / To dropdown ke liye purane LR ki jagah ke naam."""
    return _uniq_vals("frm", "to")

@st.cache_data(ttl=60, show_spinner=False)
def truck_names():
    return _uniq_vals("truck", norm=truck_key)

def _place_pick_cb(k):
    ss = st.session_state
    if ss.get("pick_" + k):
        ss["f_" + k] = ss["pick_" + k]
    ss["pick_" + k] = None

def _party_pick_cb(who):
    """Dropdown se party chuni to naam, GSTIN aur address form mein bhar do."""
    ss = st.session_state
    k = ss.get("pick_" + who)
    if k:
        r = bill_parties().get(k)
        if r:
            ss["f_" + who] = r.get("name", ""); ss[f"f_{who}_addr"] = r.get("addr", "")
            ss["f_cnor_gst" if who == "consignor" else "f_cnee_gst"] = r.get("gstin", "")
        else:   # sirf purane LR mein naam hai, list mein nahi
            ss["f_" + who] = party_names().get(k, k); _party_gst_cb(who)
    ss["pick_" + who] = None   # dropdown wapas khaali - agli baar phir chun sakein

def _truck_up_cb():
    st.session_state["f_truck"] = truck_key(st.session_state.get("f_truck"))

def _gst_upper_cb(k):
    st.session_state[k] = re.sub(r"\s+", "", str(st.session_state.get(k, ""))).upper()

# ---------- LR copies: 1 ya 4 (user ki choice, yaad rehti hai) ----------
def lr_all_copies():
    return [x.strip().upper() for x in str(cfg("LR_COPIES", "CONSIGNEE COPY,CONSIGNOR COPY,DRIVER COPY,TRANSPORTER COPY")).split(",") if x.strip()]

def lr_copy_mode():
    m = st.session_state.get("lr_ncopy") or cfg("LR_COPY_MODE", "1")
    return "1" if str(m) == "1" else "all"

def lr_copy_list():
    allc = lr_all_copies()
    return [""] if lr_copy_mode() == "1" or not allc else allc

def _ncopy_cb(wkey):
    v = st.session_state.get(wkey, "all")
    st.session_state["lr_ncopy"] = v
    try:
        with db() as c:
            c.execute("insert or replace into settings values('LR_COPY_MODE', ?)", (v,))
        if _sb():
            cfg_save({"LR_COPY_MODE": v})
    except Exception:
        pass

def copy_choice(wkey):
    """LR PDF ki copies chunne ka option (Naya LR aur Saved LR dono jagah, ek hi choice)."""
    n = len(lr_all_copies()) or 1
    st.session_state[wkey] = lr_copy_mode()
    st.radio("LR PDF mein kitni copies?", ["1", "all"], key=wkey, horizontal=True, on_change=_ncopy_cb, args=(wkey,),
             format_func=lambda v: "1 copy" if v == "1" else f"{n} copies ({', '.join(x.title() for x in lr_all_copies())})")

# ---------- form state ----------
MAXI = 8   # ek LR mein max item lines
KEYS = ["lr_no", "consignor", "consignor_addr", "consignee", "consignee_addr", "frm", "to", "delivery", "truck",
        "weight", "cweight", "freight", "addl", "discount", "advance", "value", "invoice",
        "book_no", "mode", "ins_policy", "ins_date", "ins_amount", "ins_company"]
FTYPES = ["", "TBB", "To Pay", "Paid"]
PAYERS = ["Consignor", "Consignee", "Transporter"]
def init():
    for k in list(st.session_state.keys()):   # doosre page par jaakar lautne par bhi bhara hua form na mite
        if str(k).startswith("f_") and k != "f_wa":
            st.session_state[k] = st.session_state[k]
    for k in KEYS:
        st.session_state.setdefault("f_" + k, "")
    st.session_state.setdefault("n_items", 1)
    for i in range(MAXI):
        for p in ("ipk", "ipack", "idesc"):
            st.session_state.setdefault(f"f_{p}_{i}", "")
    st.session_state.setdefault("f_ftype", ""); st.session_state.setdefault("f_gst_by", "Consignor")
    st.session_state.setdefault("f_date", dt.date.today())
    st.session_state.setdefault("f_cnor_gst", ""); st.session_state.setdefault("f_cnee_gst", ""); st.session_state.setdefault("f_po", "")
    st.session_state.setdefault("f_rate", ""); st.session_state.setdefault("f_runit", "FIXED")
    if not st.session_state["f_lr_no"]:
        st.session_state["f_lr_no"] = st.session_state["auto_lr"] = next_lr_no(st.session_state["f_date"])
    if not st.session_state["f_book_no"]:
        st.session_state["f_book_no"] = st.session_state["auto_book"] = next_book_no(st.session_state["f_date"])
    if not st.session_state["f_mode"]:
        st.session_state["f_mode"] = "PER_BOOKING"

def _date_cb():
    """Date doosre financial year ki ho to apne aap bana hua G.R. / Booking number bhi us saal ka."""
    ss = st.session_state
    if ss.get("edit_lr"):
        return
    if ss.get("f_lr_no") == ss.get("auto_lr"):
        ss["f_lr_no"] = ss["auto_lr"] = next_lr_no(ss["f_date"])
    if ss.get("f_book_no") == ss.get("auto_book"):
        ss["f_book_no"] = ss["auto_book"] = next_book_no(ss["f_date"])

LABEL = {"lr_no": "G.R. No.", "consignor": "Consignor", "consignee": "Consignee", "frm": "From", "to": "To",
         "truck": "Truck No.",
         "weight": "Weight Actual", "cweight": "Charged Weight", "freight": "Freight Rs.", "addl": "Additional Charges", "discount": "Discount",
         "consignor_addr": "Consignor Address", "consignee_addr": "Consignee Address", "delivery": "Delivery at", "book_no": "Booking No.", "mode": "Mode",
         "ins_policy": "Policy No.", "ins_date": "Policy Date", "ins_amount": "Policy Amount", "ins_company": "Insurance Company", "advance": "Advance",
         "value": "Value", "invoice": "Invoice No."}

def apply(d):
    """Sirf wahi fields bharta hai jo bole gaye; baaki jaise hain waise rehte hain."""
    filled = []
    for who in ("consignor", "consignee"):   # pehle naam -> saved GSTIN/address, phir jo bola gaya wo upar se
        v = match_party(str(d.get(who, "") or "").strip())
        if v:
            st.session_state["f_" + who] = v; _party_gst_cb(who)
    for k in KEYS:
        if k in ("weight", "cweight", "book_no", "mode"):
            continue
        v = str(d.get(k, "") or "").strip()
        if k == "truck":
            v = truck_key(v)
        if k in ("consignor", "consignee"):
            v = match_party(v)
        if v:
            st.session_state["f_" + k] = v
            filled.append(LABEL[k])
    items = d.get("items")
    if not isinstance(items, list):
        items = []
    if not items and any(d.get(x) for x in ("packages", "packing", "descr")):
        items = [{"packages": d.get("packages", ""), "packing": d.get("packing", ""), "descr": d.get("descr", "")}]
    items = [it for it in items if isinstance(it, dict) and any(str(it.get(x, "") or "").strip() for x in ("packages", "packing", "descr"))][:MAXI]
    if items:
        st.session_state["n_items"] = len(items)
        for i in range(MAXI):
            it = items[i] if i < len(items) else {}
            st.session_state[f"f_ipk_{i}"] = str(it.get("packages", "") or "").strip()
            st.session_state[f"f_ipack_{i}"] = str(it.get("packing", "") or "").strip()
            st.session_state[f"f_idesc_{i}"] = str(it.get("descr", "") or "").strip()
        filled.append(f"Items ({len(items)})")
    for k, uk in (("weight", "wunit"), ("cweight", "cunit")):
        w, u = str(d.get(k, "") or "").strip(), str(d.get(uk, "") or "").strip()
        if w or u == "Fixed":
            st.session_state["f_" + k] = parse_wt(f"{w} {u}")[0]
            filled.append(LABEL[k])
    if d.get("ftype") in ("TBB", "To Pay", "Paid"):
        st.session_state["f_ftype"] = d["ftype"]
        filled.append("Freight type")
    try:
        if d.get("date"):
            st.session_state["f_date"] = dt.date.fromisoformat(d["date"]); _date_cb()
    except ValueError:
        pass
    for who, gk in (("consignor", "f_cnor_gst"), ("consignee", "f_cnee_gst")):
        g = _gkey(d.get(who + "_gst"))
        if g:
            st.session_state[gk] = g; filled.append(who.capitalize() + " GSTIN")
            r = party_find(st.session_state["f_" + who], g)
            if r and r.get("addr") and not str(d.get(who + "_addr") or "").strip():
                st.session_state[f"f_{who}_addr"] = r["addr"]
    if d.get("gst_by") in PAYERS:
        st.session_state["f_gst_by"] = d["gst_by"]; filled.append("GST by")
    if num(d.get("freight")) == 0:
        _lr_rate_cb()   # rate pehle se bhara ho to freight apne aap
    return filled

def num(x):
    try:
        return float(str(x).replace(",", "") or 0)
    except ValueError:
        return 0.0

def get_items(ss):
    out = []
    for i in range(int(ss.get("n_items", 1))):
        it = {"packages": str(ss.get(f"f_ipk_{i}", "")).strip(), "packing": str(ss.get(f"f_ipack_{i}", "")).strip(),
              "descr": re.sub(r"\s*\n\s*", " ", str(ss.get(f"f_idesc_{i}", ""))).strip()}
        if any(it.values()):
            out.append(it)
    return out

def parse_wt(text):
    """Actual Wt box ka text ('2 MT', '500 kg', '2.5 ton', 'Fixed', '5 MT fixed') ->
    (chhapne wala text, unit 'KG'/'MT'/'Fixed'). Unit na likha ho to KG."""
    t = str(text or "").strip()
    if not t:
        return "", "KG"
    low = t.lower()
    m = re.search(r"\d[\d,]*(?:\.\d+)?", t)
    n = m.group(0).replace(",", "") if m else ""
    fixed = "fix" in low
    low = re.sub(r"fix(ed)?", " ", low)   # '3mtfixed' jaisa likha ho to bhi MT pakde
    # number se chipka unit bhi chalega: 3MT, 3mt, 2.5ton, 500kg
    if re.search(r"(?<![a-z])(mt|m\.\s*t\.?|tons?|tonnes?|tn)(?![a-z])|टन", low):
        base = "MT"
    elif re.search(r"(kg|kgs|kilo|किलो)", low):
        base = "KG"
    else:
        base = "KG" if n else ""
    if fixed:
        return (f"{n} {base} FIXED".replace("  ", " ") if n else "FIXED"), "Fixed"
    return (f"{n} {base}" if n else t), (base or "KG")

def wtxt(d, which="weight"):
    """Weight ka text: '2 MT', '500 KG', 'FIXED'. Charged na likha ho to Actual jitna hi."""
    v = str(d.get(which, "") or "").strip()
    if which == "cweight" and not v:
        return wtxt(d, "weight")
    unit = d.get("wunit" if which == "weight" else "cunit") or "KG"
    if v and not re.search(r"[A-Za-z\u0900-\u097F]", v):
        return f"{v} {unit}"
    return v

def wprint(t):
    """Chhapne ka roop unki copy jaisa: '23000 KG' -> '23000.000 kg', '23 MT' -> '23.000 MT'."""
    m = re.fullmatch(r"(\d+(?:\.\d+)?) (KG|MT)( FIXED)?", str(t or ""))
    return f"{float(m.group(1)):.3f} {'kg' if m.group(2) == 'KG' else 'MT'}{m.group(3) or ''}" if m else str(t or "")

def items_summary(items):
    """DB / list / WhatsApp ke liye chhota saar."""
    pk = [it["packages"] for it in items if it["packages"]]
    try:
        total = f"{sum(float(x) for x in pk):g}" if pk else ""
    except ValueError:
        total = " + ".join(pk)
    packing = ", ".join(dict.fromkeys(it["packing"] for it in items if it["packing"]))
    descr = "; ".join(it["descr"] for it in items if it["descr"])
    return total, packing, descr

# ---------- QR code ----------
def lr_qr_text(d):
    """QR mein LR ki zaroori details (scan karne par text dikhta hai)."""
    try:
        dd = dt.date.fromisoformat(d["date"]).strftime("%d-%m-%Y")
    except ValueError:
        dd = d["date"]
    goods = "; ".join(" ".join(x for x in (it["packages"], it["packing"], it["descr"]) if x) for it in (d.get("items") or []))
    rows = [("G.R. No", d["lr_no"]), ("Date", dd), ("From", d["frm"]), ("To", d["to"]), ("Consignor", d["consignor"]),
            ("Consignee", d["consignee"]), ("Truck", d["truck"]), ("Goods", goods[:70]),
            ("Wt", wtxt(d)), ("Freight", (str(d.get("ftype") or "") + (f" Rs {lr_total(d):g}" if lr_total(d) else "")).strip()),
            ("Inv", d.get("invoice", "")[:40])]
    return "\n".join(f"{k}: {v}" for k, v in rows if v)

import re, base64, hmac, hashlib, zlib

_F = ["lr_no", "date", "frm", "to", "consignor", "consignee", "truck", "weight", "cweight", "ftype",
      "freight", "advance", "rate", "addl", "discount", "value", "invoice", "consignor_addr", "consignee_addr", "delivery",
      "book_no", "mode", "runit", "gst_by", "ver", "ins_policy", "ins_date", "ins_amount", "ins_company"]

def _qr_secret():
    return str(S.get("QR_SECRET") or S.get("SUPABASE_KEY") or "medhaansh-voice-lr").encode()

def _clean(x):
    return str(x or "").replace("\x1f", " ").replace("\x1e", " ").replace("\x1d", " ")

def lr_token(d, descr_max=None):
    """LR ki saari details ek chhote, signed token mein (database ke bina link se LR wapas ban jaata hai)."""
    items = d.get("items") or []
    rows = []
    for it in items:
        ds = _clean(it["descr"])
        rows.append("\x1f".join([_clean(it["packages"]), _clean(it["packing"]), ds[:descr_max] if descr_max else ds]))
    head = "\x1f".join(_clean(d.get(k, "")) for k in _F) + "\x1f" + ("1" if d.get("sign", True) else "0") + "\x1f" + _clean(d.get("wunit") or "KG") + "\x1f" + _clean(d.get("cunit") or "KG")
    head += "\x1f" + _clean(d.get("consignor_gst", "")) + "\x1f" + _clean(d.get("consignee_gst", "")) + "\x1f" + _clean(d.get("po_no", ""))   # purane QR mein ye nahi the - koi dikkat nahi
    raw = (head + "\x1d" + "\x1e".join(rows)).encode("utf-8")
    co = zlib.compressobj(9, zlib.DEFLATED, -15)
    comp = co.compress(raw) + co.flush()
    sig = hmac.new(_qr_secret(), comp, hashlib.sha256).digest()[:6]
    return base64.urlsafe_b64encode(sig + comp).decode().rstrip("=")

def lr_from_token(tok):
    b = base64.urlsafe_b64decode(tok + "=" * (-len(tok) % 4))
    sig, comp = b[:6], b[6:]
    if not hmac.compare_digest(sig, hmac.new(_qr_secret(), comp, hashlib.sha256).digest()[:6]):
        raise ValueError("signature galat")
    do = zlib.decompressobj(-15)
    raw = do.decompress(comp, 20000).decode("utf-8")
    head, _, rest = raw.partition("\x1d")
    p = head.split("\x1f")
    d = {k: p[i] if i < len(p) else "" for i, k in enumerate(_F)}
    d["sign"] = (p[len(_F)] != "0") if len(p) > len(_F) else True
    d["wunit"] = p[len(_F) + 1] if len(p) > len(_F) + 1 and p[len(_F) + 1] else "KG"
    d["cunit"] = p[len(_F) + 2] if len(p) > len(_F) + 2 and p[len(_F) + 2] else "KG"
    d["consignor_gst"] = p[len(_F) + 3] if len(p) > len(_F) + 3 else ""
    d["consignee_gst"] = p[len(_F) + 4] if len(p) > len(_F) + 4 else ""
    d["po_no"] = p[len(_F) + 5] if len(p) > len(_F) + 5 else ""
    items = []
    for r in rest.split("\x1e") if rest else []:
        q = (r.split("\x1f") + ["", "", ""])[:3]
        items.append({"packages": q[0], "packing": q[1], "descr": q[2]})
    d["items"] = items
    d["packages"], d["packing"], d["descr"] = items_summary(items)
    return d

def _app_url():
    base = str(cfg("APP_URL")).strip().rstrip("/")
    return base if not base or base.startswith("http") else "https://" + base

def lr_qr_on():
    """LR par 'Scan to open' QR sirf online link hone par (offline LR bilkul unki copy jaisi rahe)."""
    return bool(_app_url()) and cfg("LR_QR").strip().upper() not in ("NO", "N", "NAHI", "OFF", "0")

def _short_sig(no):
    return hmac.new(_qr_secret() + b"/id", _norm_no(no).encode(), hashlib.sha256).hexdigest()[:12]

def lr_qr_payload(d):
    """Online: LR kholne ka chhota link. Supabase na ho to link mein hi LR ki details. APP_URL na ho to details ka text."""
    base = _app_url()
    if not base:
        return lr_qr_text(d)
    if _sb():
        from urllib.parse import quote
        return f"{base}/?gr={quote(str(d['lr_no']).strip(), safe='')}&s={_short_sig(d['lr_no'])}"
    url = base + "/?lr=" + lr_token(d)
    return url if len(url) <= 700 else base + "/?lr=" + lr_token(d, descr_max=40)

def pdf_name(d):
    """PDF ki file ka naam = Consignor + LR number + date (search karna aasaan)."""
    import unicodedata
    def clean(x, n):
        t = "".join(ch if (unicodedata.category(ch)[0] in "LMN" or ch in " .-_") else " " for ch in str(x or ""))
        return re.sub(r"\s+", " ", t).strip(" .")[:n]
    try:
        ds = dt.date.fromisoformat(str(d.get("date"))).strftime("%d-%m-%Y")
    except Exception:
        ds = ""
    return " ".join(x for x in (clean(d.get("consignor"), 50), clean(d.get("lr_no"), 20), ds) if x) + ".pdf"

def fit_a4(pdf_bytes, landscape=True, margin=18):
    """Har page ko A4 par (printer ke kinare chhod kar) poora fit karo - koi column na kate."""
    try:
        import pymupdf as fitz
    except ImportError:
        try:
            import fitz
        except ImportError:
            return pdf_bytes
    src = fitz.open(stream=pdf_bytes, filetype="pdf")
    out = fitz.open()
    W, H = (842, 595) if landscape else (595, 842)
    for i in range(len(src)):
        r = src[i].rect
        sc = min((W - 2 * margin) / r.width, (H - 2 * margin) / r.height)
        w, h = r.width * sc, r.height * sc
        x0, y0 = (W - w) / 2, margin if not landscape else (H - h) / 2
        pg = out.new_page(width=W, height=H)
        pg.show_pdf_page(fitz.Rect(x0, y0, x0 + w, y0 + h), src, i)
    out.set_metadata(src.metadata or {})
    return out.tobytes(garbage=3, deflate=True)

def _html_box(html, height):
    """Naye Streamlit mein st.iframe, purane mein components.html."""
    if hasattr(st, "iframe"):
        st.iframe(html, height=height)
    else:
        import streamlit.components.v1 as components
        components.html(html, height=height)

def print_button(pdf_bytes, label="🖨️ Print", key="p", auto=False):
    """Button dabate hi browser ka Print dialog khulta hai (PDF chhupi frame mein load hoti hai).
    Mobile par PDF naye tab mein khulti hai, wahan se Share > Print karein."""
    b64 = base64.b64encode(pdf_bytes).decode()
    _html_box(f"""
<style>
 body{{margin:0;font-family:"Source Sans Pro",sans-serif}}
 button{{width:100%;height:40px;border-radius:8px;border:1px solid rgba(49,51,63,.25);background:#fff;
   font-size:15px;cursor:pointer;color:#31333F}}
 button:hover{{border-color:#ff4b4b;color:#ff4b4b}}
</style>
<button id="b">{label}</button>
<script>
const b64 = "{b64}";
function blobUrl(){{
  const bin = atob(b64); const arr = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
  return URL.createObjectURL(new Blob([arr], {{type: "application/pdf"}}));
}}
document.getElementById("b").onclick = function(){{
  const url = blobUrl();
  if (/Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent)) {{ window.open(url, "_blank"); return; }}
  let f = document.getElementById("pf");
  if (f) f.remove();
  f = document.createElement("iframe");
  f.id = "pf"; f.style.position = "fixed"; f.style.width = "1px"; f.style.height = "1px";
  f.style.border = "0"; f.style.opacity = "0"; f.src = url;
  f.onload = function(){{
    setTimeout(function(){{
      try {{ f.contentWindow.focus(); f.contentWindow.print(); }}
      catch (e) {{ window.open(url, "_blank"); }}
    }}, 300);
  }};
  document.body.appendChild(f);
}};
if ({'true' if auto else 'false'} && !/Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent)) {{ document.getElementById("b").click(); }}
</script>""", height=44)

def pdf_to_png(pdf_bytes):
    try:
        try:
            import pymupdf as fz
        except ImportError:
            import fitz as fz
        doc = fz.open(stream=pdf_bytes, filetype="pdf")
        return doc[0].get_pixmap(dpi=140).tobytes("png")
    except Exception:
        return None

def _qr(text):
    """QR banata hai reportlab ke apne encoder se (koi extra library nahi chahiye)."""
    from reportlab.graphics.barcode import qrencoder
    q = qrencoder.QRCode(None, qrencoder.QRErrorCorrectLevel.L)
    q.addData(text)
    q.make()
    return q

def qr_matrix(text):
    q = _qr(text)
    n = q.getModuleCount()
    return [[bool(q.isDark(r, c)) for c in range(n)] for r in range(n)]

def qr_png(text, box=12, border=4):
    from PIL import Image
    m = qr_matrix(text)
    n = len(m)
    im = Image.new("1", ((n + 2 * border) * box,) * 2, 1)
    px = im.load()
    for r, row in enumerate(m):
        for c, v in enumerate(row):
            if v:
                for y in range((r + border) * box, (r + border + 1) * box):
                    for x in range((c + border) * box, (c + border + 1) * box):
                        px[x, y] = 0
    buf = io.BytesIO()
    im.convert("L").save(buf, "PNG")
    return buf.getvalue()

# ---------- PDF (Medhaansh ka apna Goods Receipt format) ----------
# Code string mein hai taaki Streamlit ka 'magic' har draw call ka None screen par na chhape.
_PDF_SRC = r'''
from reportlab.lib.utils import simpleSplit, ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
_HERE = os.path.dirname(os.path.abspath(__file__))
LOGO = os.path.join(_HERE, "logo.png")
SIGN = os.path.join(_HERE, "signature.png")
STAMP = os.path.join(_HERE, "stamp.png")   # gol rubber stamp (LR aur bill dono par sign ke neeche)
UPI = os.path.join(_HERE, "upi_qr.png")    # PhonePe / UPI Scan & Pay QR
INKC = (0.08, 0.08, 0.10)

def _tick(c, x, ytop, kind, PH):
    """8x8 ka box; kind: 'v' = tick, 'x' = cross, '' = khaali."""
    Y = lambda y: PH - y
    c.setStrokeColorRGB(*INKC); c.setLineWidth(0.9); c.rect(x, Y(ytop + 8), 8, 8, stroke=1, fill=0)
    c.setLineWidth(1.2)
    if kind == "v":
        c.line(x + 1.5, Y(ytop + 4), x + 3.5, Y(ytop + 6.2)); c.line(x + 3.5, Y(ytop + 6.2), x + 6.8, Y(ytop + 1.2))
    elif kind == "x":
        c.line(x + 1.5, Y(ytop + 6.5), x + 6.5, Y(ytop + 1.5)); c.line(x + 1.5, Y(ytop + 1.5), x + 6.5, Y(ytop + 6.5))

def make_pdf(d, reprint=False):
    """Medhaansh Transport Company ka Goods Receipt - A4 landscape, unki apni copy ke naap par."""
    PW, PH = 841.0, 595.0
    COMPANY = cfg("COMPANY_NAME")
    gst = cfg("GSTIN").strip().upper()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(PW, PH))
    c.setTitle(f"GR {d.get('lr_no', '')}")
    Y = lambda y: PH - y
    B, R = "Helvetica-Bold", "Helvetica"
    def T(x, y, s, sz=7.5, f=R, al="l", maxw=None, rgb=INKC, lo=4.5):
        s = re.sub(r"\s+", " ", str(s or ""))
        if not s.strip():
            return
        while maxw and stringWidth(s, f, sz) > maxw and sz > lo:
            sz -= 0.25
        if maxw and stringWidth(s, f, sz) > maxw:
            while s and stringWidth(s + "...", f, sz) > maxw:
                s = s[:-1]
            s += "..."
        c.setFillColorRGB(*rgb); c.setFont(f, sz)
        {"l": c.drawString, "c": c.drawCentredString, "r": c.drawRightString}[al](x, Y(y), s)
    def L(x1, y1, x2, y2, w=0.75):
        c.setStrokeColorRGB(*INKC); c.setLineWidth(w); c.line(x1, Y(y1), x2, Y(y2))
    def IMG(path, x, ytop, w, h, keep=True):
        if os.path.exists(path):
            try:
                c.drawImage(ImageReader(path), x, Y(ytop + h), w, h, preserveAspectRatio=keep, anchor="c", mask="auto")
            except Exception:
                pass
    def para(x, y, text, sz, w, maxl, step, f=R):
        """Lamba text: pehle ek line, na aaye to chhota karke maxl line."""
        text = re.sub(r"\s+", " ", str(text or "")).strip()
        if stringWidth(text, f, sz) <= w:
            T(x, y, text, sz, f); return
        s2 = sz
        ln = simpleSplit(text, f, s2, w)
        while len(ln) > maxl and s2 > 5:
            s2 -= 0.25; ln = simpleSplit(text, f, s2, w)
        if len(ln) > maxl:
            ln = ln[:maxl - 1] + [" ".join(ln[maxl - 1:])]
        y0 = y - step * (len(ln) - 1) / 2
        for k_, t in enumerate(ln):
            T(x, y0 + k_ * step, t, s2, f, maxw=w)
    X0, X1 = 28.0, 813.89
    try:
        dd = dt.date.fromisoformat(str(d.get("date"))).strftime("%d-%m-%Y")
    except ValueError:
        dd = d.get("date")
    kg = lambda which: wprint(wtxt(d, which))
    money = lambda v: f"{num(v):.2f}"

    for COPY in lr_copy_list():
        c.setFillColorRGB(1, 1, 1); c.rect(0, 0, PW, PH, fill=1, stroke=0)
        if reprint:
            c.saveState(); c.translate(205, Y(345)); c.rotate(25)
            c.setFillColorRGB(0.55, 0.42, 0.2, alpha=0.18); c.setFont(B, 46); c.drawString(0, 0, "DUPLICATE / REPRINT")
            c.restoreState()
        if COPY:
            T(X1, 22, COPY, 8.5, B, "r")
        # ---- khaane ----
        c.setStrokeColorRGB(*INKC); c.setLineWidth(0.9); c.rect(X0, Y(567), X1 - X0, 539, stroke=1, fill=0)
        for a in ((176, 28, 176, 130), (X0, 130, X1, 130), (176, 113, X1, 113), (420.945, 130, 420.945, 202), (X0, 202, X1, 202),
                  (223, 202, 223, 487), (508, 202, 508, 487), (X0, 487, X1, 487), (X0, 300, 223, 300), (X0, 344, 223, 344),
                  (291, 202, 291, 412), (223, 226, 508, 226), (223, 412, 508, 412), (508, 250, X1, 250), (508, 272, X1, 272),
                  (508, 298, X1, 298), (508, 324, X1, 324), (508, 350, X1, 350), (508, 376, X1, 376), (508, 402, X1, 402),
                  (508, 428, X1, 428)):
            L(*a)
        # ---- G.R. No. ----
        T(38, 50, "G.R. No.", 10.5, B)
        T(36, 82, d.get("lr_no"), 10, B, maxw=134, rgb=(0.75, 0.12, 0.12))
        if d.get("book_no"):
            T(36, 104, "Booking: " + str(d["book_no"]), 7.5, maxw=136)
        T(36, 118, f"Version: v{int(num(d.get('ver')) or 1)}", 7.5)
        # ---- company ----
        T(186, 43, "GSTIN : " + gst if gst else "", 8, B)
        T(186, 55, "PAN No. : " + gst[2:12] if len(gst) == 15 else "", 8, B)
        T(494.95, 44, "Goods Receipt at Owner Risk", 8.5, B, "c")
        T(804.6, 43, "Mob. : " + cfg("MOBILES") if cfg("MOBILES") else "", 8, B, "r", maxw=230)
        sz = 14.5
        while stringWidth(COMPANY, B, sz) > 400 and sz > 8:
            sz -= 0.5
        nw = stringWidth(COMPANY, B, sz)
        xs = 496.55 - (68 + nw) / 2
        IMG(LOGO, xs, 60, 58, 28)
        T(xs + 68, 74, COMPANY, sz, B)
        T(495.55, 86, cfg("TAGLINE"), 8, B, "c", maxw=620)
        T(496.75, 98, "Add. : " + cfg("COMPANY_ADDRESS").replace("\n", ", "), 7.5, R, "c", maxw=622)
        T(494.95, 109, "Received goods as Detailed below for transport Subject to condition overleaf", 7.3, R, "c")
        T(186, 125, "From : " + str(d.get("frm") or ""), 8.5, B, maxw=224)
        T(416, 125, "To : " + str(d.get("to") or ""), 8.5, B, maxw=305)
        T(804.2, 125, f"Date : {dd}", 8.5, B, "r")
        # ---- consignor / consignee ----
        for x, who, w, xs_ in ((36, "consignor", 378, 273), (428.9, "consignee", 378, 665.9)):
            g = str(d.get(who + "_gst") or "").strip().upper()
            T(x, 146, f"{who.capitalize()} : {d.get(who) or ''}", 8.5, B, maxw=w)
            para(x, 162, "Address : " + str(d.get(who + "_addr") or ""), 7.5, w, 2, 8)
            T(x, 178, "GSTIN No. : " + g, 8)
            T(xs_, 178, "State Code : " + (g[:2] if g[:2].isdigit() else ""), 8)
        T(36, 194, "Delivery at : " + (str(d.get("delivery") or "").strip() or city_of(d.get("to"))), 8.5, B, maxw=378)
        T(428.9, 194, "Truck No : " + str(d.get("truck") or ""), 8.5, B, maxw=378)
        # ---- insurance ----
        T(36, 216, "The customer has not insured the Consignment", 7.5, B)
        T(36, 227, "or he insured the Consignment", 7.5, B)
        for y, lab, k in ((245, "Policy No : ", "ins_policy"), (259, "Date : ", "ins_date"), (273, "Amount : ", "ins_amount"), (287, "Company : ", "ins_company")):
            v = str(d.get(k) or "").strip()
            T(36, y, lab + (v or "_" * 24), 7.5, maxw=182)
        T(36, 316, "Party is responsible for illegal Goods Octroi.", 7.5, B)
        T(36, 330, "Delivery note valid up to 15 days.", 7.5)
        # ---- bank ----
        T(36, 360, "BANK DETAILS :", 8, B)
        T(36, 378, "A/C No. : " + cfg("BANK_AC"), 7.8, B, maxw=182)
        T(36, 394, "Bank Name : " + cfg("BANK_NAME"), 7.8, maxw=182)
        T(36, 410, "Branch : " + cfg("BANK_BRANCH"), 7.8, maxw=182)
        T(36, 426, "IFSC Code : " + cfg("BANK_IFSC"), 7.8, B, maxw=182)
        if os.path.exists(UPI):
            T(36, 457, "Scan & Pay (UPI):", 7.5, B)
            IMG(UPI, 167, 433, 48, 48, keep=False)
        # ---- goods ----
        T(229, 218, "PACKAGES", 8, B); T(301, 218, "NATURE OF GOODS SAID TO CONTAIN", 8, B)
        items = d.get("items") or []
        extra = [f"{lab} : {str(d.get(k) or '').strip()}" for lab, k in (("Invoice No.", "invoice"), ("PO No.", "po_no"), ("Value", "value"))
                 if str(d.get(k) or "").strip()]   # khaali ho to kuch nahi chhapta
        bottom = 406 - 11 * len(extra)
        for k_, t in enumerate(extra):
            T(301, bottom + 11 * (k_ + 1) - 3, t, 7.8, maxw=200)
        n = max(1, len(items))
        pitch = min(34.0, (bottom - 244) / n)
        for i, it in enumerate(items):
            y = 252 + i * pitch
            T(243, y + 2, it.get("packages"), 11 if n < 6 else 9.5, B, maxw=46)
            pk = str(it.get("packing") or "").strip()
            ds = re.sub(r"\s+", " ", str(it.get("descr") or "")).strip()
            line = " - ".join(x for x in (ds, pk) if x)
            ml = max(1, int((pitch if n > 1 else 130) // 7.6))
            s2 = 8.8; ln = simpleSplit(line, R, s2, 200)
            while (len(ln) > ml or (n > 1 and len(ln) * (s2 + 1.2) > pitch + 0.5)) and s2 > 6.4:
                s2 -= 0.25; ln = simpleSplit(line, R, s2, 200)
            if len(ln) > ml:
                ln = ln[:ml - 1] + [" ".join(ln[ml - 1:])]
            for k_, t in enumerate(ln):
                T(301, y + k_ * (s2 + 1.2), t, s2, maxw=202)
        # ---- GST kaun bharega ----
        T(243, 430, "GST on Freight @5% under (Reverse Charge", 8, B)
        T(269, 444, "Mechanism will be deposited by)", 8, B)
        by = d.get("gst_by") or "Consignor"
        for x, who in ((241, "Consignor"), (325, "Consignee"), (409, "Transporter")):
            _tick(c, x, 463, "v" if by == who else ("x" if who == "Transporter" else ""), PH)
            T(x + 12, 470, who, 8, B)
        # ---- weight / freight ----
        T(514, 217, "Weight", 7.5, B); T(582, 217, "Charged Wt", 7.5, B)
        T(512, 235, kg("weight"), 7.5, maxw=66); T(582, 235, kg("cweight"), 7.5, maxw=72)
        ru = d.get("runit") if num(d.get("rate")) else "FIXED"
        T(658, 217, "Basis: " + ({"MT": "PER_MT", "KG": "PER_KG"}[ru] + f" @ {num(d.get('rate')):g}" if ru in ("MT", "KG") else "FIXED"), 7.5, B, maxw=152)
        T(658, 235, "Mode: " + (str(d.get("mode") or "").strip() or "PER_BOOKING"), 7.5, maxw=152)
        T(516, 266, "FREIGHT", 8.5, B); T(723, 266, "Amount (INR)", 8, B)
        tot = lr_total(d)
        for y, lab, v, bold in ((290, "Freight", d.get("freight"), 0), (316, "Additional Charges", d.get("addl"), 0), (342, "Discount", d.get("discount"), 0),
                                (368, "Total", tot, 1), (394, "Advance", d.get("advance"), 0), (420, "Grand Total / Bal.", tot - num(d.get("advance")), 1)):
            T(516, y, lab, 8, B if bold else R); T(723, y, money(v), 8.5, B if bold else R, maxw=88)
        if d.get("ftype"):   # sirf chuna ho to
            T(516, 450, {"TBB": "TO BE BILLED (TBB)", "To Pay": "TO PAY", "Paid": "PAID"}.get(d["ftype"], d["ftype"]), 11, B)
        T(516, 477, "GST Payable on Reverse Charges", 7.8, B)
        # ---- neeche: sign ----
        T(36, 499, "Goods accepted for carriage on the terms and conditions printed overleaf.", 7.5)
        T(40, 549, "Sign. of Consignor or his Agent", 8.5, B)
        L(345.945, 533, 495.945, 533)
        T(414.2, 549, "Receiver's Signature & Stamp", 8.5, B, "c")
        T(543.9, 500, "For : " + COMPANY, 8.5, B, maxw=262)
        if d.get("sign", True):
            IMG(STAMP, 629.9, 504, 54, 50)
            IMG(SIGN, 603.9, 512, 108, 34)
        T(654.9, 562, "Authorized Signatory", 7.5, R, "c")
        if lr_qr_on():   # sirf online: scan karne par yahi LR phone mein khulta hai
            try:
                _draw_qr(c, lr_qr_payload(d), 286, 492, 56, PH)
                T(314, 558, "Scan to open LR", 6.5, B, "c")
            except Exception:
                pass
        c.showPage()
    c.save()
    return buf.getvalue()
'''
exec(compile(_PDF_SRC, 'pdf_code', 'exec'), globals())

def prep_png(data, ink=None, max_w=700):
    """Logo/signature ki photo ko transparent PNG banata hai (light ya kaale background se)."""
    from PIL import Image, ImageFilter, ImageDraw
    im = Image.open(io.BytesIO(data))
    im.load()
    if im.width > 1100:
        im = im.resize((1100, int(im.height * 1100 / im.width)), Image.LANCZOS)
    if im.mode in ("RGBA", "LA") and im.getchannel("A").getextrema()[0] < 250:
        out = im.convert("RGBA")
    else:
        g = im.convert("L")
        mean = g.resize((1, 1), Image.BOX).getpixel((0, 0))
        if mean > 100:      # halka background (safed/copy ka kaagaz), gehri lakeer
            import numpy as np
            a = np.asarray(im.convert("RGB")).astype(np.float32)
            gg = a.mean(axis=2)
            gi = Image.fromarray(gg.astype(np.uint8))
            bg = np.asarray(gi.filter(ImageFilter.MaxFilter(23)).filter(ImageFilter.GaussianBlur(18))).astype(np.float32)
            al = np.clip((np.clip(bg - gg, 0, 255) - 38) / 45.0, 0, 1)
            al = al ** 0.7                               # halki lakeer thodi gehri
            strong = al > 0.8
            if ink:
                col = tuple(ink)                         # signature: tay kiya hua ink rang
            else:                                        # logo: photo ka apna rang (aam taur par kaala)
                col = tuple(int(x) for x in (np.median(a[strong], axis=0) if strong.sum() > 50 else (0, 0, 0)))
            out = Image.new("RGBA", im.size, col + (0,))
            out.putalpha(Image.fromarray((al * 255).astype(np.uint8)))
        else:               # kaala background, patli outline wali lakeer
            mask = g.point(lambda v: 255 if v > 8 else 0).filter(ImageFilter.MaxFilter(3))
            fl = mask.copy()
            ImageDraw.floodfill(fl, (0, 0), 128)
            filled = fl.point(lambda v: 0 if v == 128 else 255).filter(ImageFilter.MinFilter(3))
            alpha = filled.filter(ImageFilter.GaussianBlur(1.2))
            out = Image.new("RGBA", im.size, tuple(ink or (10, 25, 140)) + (0,))
            out.putalpha(alpha)
    box = out.getchannel("A").point(lambda v: 255 if v > 20 else 0).getbbox()
    if box:
        m = 6
        out = out.crop((max(0, box[0] - m), max(0, box[1] - m), min(out.width, box[2] + m), min(out.height, box[3] + m)))
    if out.width > max_w:
        out = out.resize((max_w, int(out.height * max_w / out.width)), Image.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()

# ---------- WhatsApp par PDF bhejna (Meta WhatsApp Cloud API) ----------
def wa_ready():
    return bool(S.get("WA_TOKEN") and S.get("WA_PHONE_ID"))

def wa_number(raw):
    n = "".join(ch for ch in str(raw or "") if ch.isdigit())
    return "91" + n if len(n) == 10 else n

def send_wa(pdf_bytes, fname, to, caption, summary):
    """PDF ko WhatsApp par bhejta hai. WA_TEMPLATE ho to approved template (kabhi bhi chalta hai),
    warna seedha document (sirf tab jab samne wale ne pichhle 24 ghante mein business number ko message kiya ho)."""
    import requests
    ver = S.get("WA_API_VERSION", "v25.0")
    base = f"https://graph.facebook.com/{ver}/{S['WA_PHONE_ID']}"
    head = {"Authorization": "Bearer " + str(S["WA_TOKEN"])}
    r = requests.post(base + "/media", headers=head, timeout=60,
                      data={"messaging_product": "whatsapp", "type": "application/pdf"},
                      files={"file": (fname, pdf_bytes, "application/pdf")})
    if r.status_code >= 300:
        raise RuntimeError("PDF upload fail: " + r.text[:300])
    media_id = r.json()["id"]
    to = wa_number(to)
    if S.get("WA_TEMPLATE"):
        msg = {"messaging_product": "whatsapp", "to": to, "type": "template",
               "template": {"name": S["WA_TEMPLATE"], "language": {"code": S.get("WA_LANG", "en")},
                            "components": [
                                {"type": "header", "parameters": [{"type": "document", "document": {"id": media_id, "filename": fname}}]},
                                {"type": "body", "parameters": [{"type": "text", "text": summary}]}]}}
    else:
        msg = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, "type": "document",
               "document": {"id": media_id, "filename": fname, "caption": caption}}
    r = requests.post(base + "/messages", headers=head, json=msg, timeout=60)
    if r.status_code >= 300:
        raise RuntimeError(r.text[:400])
    return r.json()

def wa_after_download(pdf_bytes, fname, to, caption, summary):
    try:
        send_wa(pdf_bytes, fname, to, caption, summary)
        st.session_state["msg2"] = ("success", f"PDF WhatsApp par {wa_number(to)} ko bhej diya gaya.")
    except Exception as e:
        st.session_state["msg2"] = ("error", f"WhatsApp par nahi gaya: {e}")

MIME = {"wav": "audio/wav", "mp3": "audio/mp3", "m4a": "audio/aac", "aac": "audio/aac",
        "ogg": "audio/ogg", "opus": "audio/ogg", "oga": "audio/ogg", "flac": "audio/flac"}

def do_fill():
    ss = st.session_state
    text = ss.get("spoken", "").strip()
    g = ss.get("audio_gen", 0)
    up, mic = ss.get(f"upl_{g}"), ss.get(f"mic_{g}")
    src = up or mic
    try:
        if not (S.get("GEMINI_API_KEY") or S.get("ANTHROPIC_API_KEY")):
            ss["msg"] = ("error", "API key nahi mili. .streamlit/secrets.toml mein GEMINI_API_KEY daalein, phir app dobara chalayein. Tab tak form haath se bhar sakte hain.")
            return
        if src is not None:
            data = src.getvalue()
            h = hash(data)
            if ss.get("last_audio") != h or not text:
                ext = (src.name.rsplit(".", 1)[-1].lower() if up else "wav")
                mime = MIME.get(ext, "audio/wav")
                fname = "voice." + ("ogg" if ext in ("opus", "oga") else ext)
                ss["spoken"] = text = transcribe(data, mime, fname)
                ss["last_audio"] = h
        if not text:
            ss["msg"] = ("warning", "Pehle bolein, audio file upload karein ya likhein.")
            return
        filled = apply(extract(text))
        empty = [LABEL[k] for k in ("consignor", "consignee", "frm", "to", "truck", "weight", "freight") if not ss["f_" + k]]
        if not get_items(ss):
            empty.insert(0, "Items")
        if filled:
            m = f"{len(filled)} field bhare: " + ", ".join(filled) + "."
            if empty:
                m += " Baaki haath se bharein: " + ", ".join(empty) + "."
            ss["msg"] = ("success", m + " Check karke theek karein.")
        else:
            ss["msg"] = ("warning", "Awaaz/text mein koi field nahi mila. Form haath se bhar sakte hain, ya dobara bolkar dekhein.")
    except Exception as e:
        ss["msg"] = ("error", f"Error: {e}")

def add_item():
    if st.session_state["n_items"] < MAXI:
        st.session_state["n_items"] += 1

def del_item():
    n = st.session_state["n_items"]
    if n > 1:
        for p in ("ipk", "ipack", "idesc"):
            st.session_state[f"f_{p}_{n - 1}"] = ""
        st.session_state["n_items"] = n - 1

def _lr_key_del(key):
    """Edit mein LR ka number badla (ya purane number mein space tha) to purani entry hatao."""
    sb = _sb()
    if sb:
        import requests
        _chk(requests.delete(sb[0] + "/rest/v1/" + SB_TABLE, headers=sb[1], params={"lr_no": "eq." + str(key)}, timeout=20))
    else:
        with db() as c:
            c.execute("delete from lr where lr_no=?", (str(key),))
    st.cache_data.clear()


def save_current(d, auto=False):
    """LR ko save/update karta hai. auto=True: PDF download par apne aap."""
    ss = st.session_state
    no = str(d.get("lr_no", "")).strip()
    d = dict(d, lr_no=no)   # LR number ke aage-peeche ka space hata do
    _old_edit = ss.get("edit_lr")
    if not no or not d["consignor"] or not d["consignee"]:
        ss["msg2"] = ("warning" if auto else "error", "G.R. No, Consignor aur Consignee zaroori hain" + (" - isliye LR save nahi hua." if auto else "."))
        return False
    try:
        if lr_exists(no) and _norm_no(_old_edit) != _norm_no(no):
            ss["msg2"] = ("error", f"LR {no} pehle se saved hai, naya save nahi hua. LR number badlein, ya 'Saved LR' se use edit karein.")
            return False
        was = _norm_no(_old_edit) == _norm_no(no)
        lr_save(d)
        if str(_old_edit or "").strip() and str(_old_edit) != no:   # number badla / purane mein space tha
            try:
                _lr_key_del(_old_edit)
            except Exception:
                pass
        ss["edit_lr"] = no; ss["edit_orig"] = dict(d)
        ss["msg2"] = ("success", f"LR {no} " + ("update ho gaya." if was else "save ho gaya."))
        return True
    except Exception as e:
        ss["msg2"] = ("error", f"LR save nahi hua: {e}")
        return False

def save_print_cb(d):
    """Save + Print: pehle LR save, phir print khulega."""
    if save_current(d):
        st.session_state["do_print_lr"] = True

def dl_cb(d, *wa):
    save_current(d, auto=True)
    if wa:
        wa_after_download(*wa)

def edit_lr_cb(d):
    ss = st.session_state
    for k in KEYS:
        ss["f_" + k] = str(d.get(k, "") or "")
    items = d.get("items") or []
    ss["n_items"] = max(1, min(len(items), MAXI))
    for i in range(MAXI):
        it = items[i] if i < len(items) else {}
        ss[f"f_ipk_{i}"] = str(it.get("packages", "") or "")
        ss[f"f_ipack_{i}"] = str(it.get("packing", "") or "")
        ss[f"f_idesc_{i}"] = str(it.get("descr", "") or "")
    ss["f_ftype"] = d.get("ftype") if d.get("ftype") in FTYPES else ""
    ss["f_gst_by"] = d.get("gst_by") if d.get("gst_by") in PAYERS else "Consignor"
    ss["f_weight"] = wtxt(d, "weight")
    ss["f_sign"] = bool(d.get("sign", True))
    ss["f_cnor_gst"] = d.get("consignor_gst", ""); ss["f_cnee_gst"] = d.get("consignee_gst", "")
    ss["f_po"] = d.get("po_no", "")
    ss["f_rate"] = str(d.get("rate", "") or "")
    ss["f_runit"] = d.get("runit") if d.get("runit") in RATE_UNITS else "FIXED"
    try:
        ss["f_date"] = dt.date.fromisoformat(str(d.get("date")))
    except ValueError:
        ss["f_date"] = dt.date.today()
    ss["edit_lr"] = d["lr_no"]; ss["edit_orig"] = dict(d)
    ss["page"] = "Naya LR"

def lr_version(d):
    """Nayi LR = v1. Saved LR mein sach mein kuch badla ho tabhi version badhta hai (sirf dobara print par nahi)."""
    ss = st.session_state; o = ss.get("edit_orig")
    if not ss.get("edit_lr") or not o or _norm_no(o.get("lr_no")) != _norm_no(d.get("lr_no")):
        return "1"
    core = lambda x: {k: v for k, v in lr_pack(x).items() if k not in ("ver", "bill", "billed_in")}
    v = int(num(o.get("ver")) or 1)
    return str(v if core(o) == core(d) else v + 1)

def _lr_rate_cb():
    """LR form: Rate, unit ya weight badla to Freight = Charged Weight (na ho to Actual) x Rate."""
    ss = st.session_state
    w, wu = parse_wt(ss.get("f_cweight") or ss.get("f_weight", ""))
    a = rate_amount(f"{w} {wu}" if w else "", ss.get("f_rate"), ss.get("f_runit"))
    if a is not None:
        ss["f_freight"] = f"{a:.2f}".rstrip("0").rstrip(".")

def reset_form():
    st.session_state["edit_lr"] = None; st.session_state["edit_orig"] = None
    st.session_state["f_date"] = dt.date.today(); st.session_state["f_wmark"] = False
    st.session_state["n_items"] = 1
    for i in range(MAXI):
        for p in ("ipk", "ipack", "idesc"):
            st.session_state[f"f_{p}_{i}"] = ""
    for k in KEYS:
        st.session_state["f_" + k] = ""
    st.session_state["f_ftype"] = ""; st.session_state["f_gst_by"] = "Consignor"
    st.session_state["f_cnor_gst"] = ""; st.session_state["f_cnee_gst"] = ""; st.session_state["f_po"] = ""
    st.session_state["f_rate"] = ""; st.session_state["f_runit"] = "FIXED"
    st.session_state["spoken"] = ""
    st.session_state["last_audio"] = None
    # mic recording aur upload ki hui file bhi hatao: naya key = naya khaali widget
    _g = st.session_state.get("audio_gen", 0)
    for _k in (f"mic_{_g}", f"upl_{_g}"):
        st.session_state.pop(_k, None)
    st.session_state["audio_gen"] = _g + 1

# ---------- BILL / INVOICE (har LR ka ek bill, GST invoice format) ----------
GST_STATES = {"01": "Jammu & Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh", "05": "Uttarakhand",
    "06": "Haryana", "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim",
    "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur", "15": "Mizoram", "16": "Tripura", "17": "Meghalaya",
    "18": "Assam", "19": "West Bengal", "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh",
    "24": "Gujarat", "26": "Dadra & Nagar Haveli and Daman & Diu", "27": "Maharashtra", "29": "Karnataka", "30": "Goa",
    "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry", "35": "Andaman & Nicobar Islands",
    "36": "Telangana", "37": "Andhra Pradesh", "38": "Ladakh", "97": "Other Territory"}
TAX_OPTS = {   # GST: RCM 5% ki table dikhe (total mein nahi judta) | Non GST: tax ka kuch nahi chhapta
    "RCM5": "GST (RCM 5%)",
    "NONE": "Non GST",
}

def tax_mode(v):
    """Purane bill/party mein 5%/12%/18% wala option tha - ab GST matlab RCM 5%."""
    v = str(v or "")
    return "RCM5" if v.startswith(("RCM", "FCM")) else "NONE"
TAX_RATE = {"NONE": 0, "RCM5": 5, "FCM5": 5, "FCM12": 12, "FCM18": 18}

def state_of(gstin, fallback=""):
    """GSTIN ke pehle 2 ank se state code. Na ho to fallback code."""
    g = str(gstin or "").strip()
    code = g[:2] if len(g) >= 2 and g[:2].isdigit() else str(fallback or "")
    return code, GST_STATES.get(code, "")

def inr(x):
    """Indian style: 1,23,456.00"""
    v = round(float(x or 0) + 1e-9, 2)
    neg = v < 0; v = abs(v)
    whole, dec = f"{v:.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        head = ",".join([head[max(0, i - 2):i] for i in range(len(head), 0, -2)][::-1])
        whole = head + "," + tail
    return ("-" if neg else "") + whole + "." + dec

_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve",
         "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]
def _w99(n):
    return _ONES[n] if n < 20 else (_TENS[n // 10] + (" " + _ONES[n % 10] if n % 10 else ""))
def _w999(n):
    h, r = divmod(n, 100)
    return ((_ONES[h] + " Hundred" + (" " if r else "")) if h else "") + (_w99(r) if r else "")
def words_in(n):
    n = int(n)
    if n == 0:
        return "Zero"
    out = []
    for div, name in ((10 ** 7, "Crore"), (10 ** 5, "Lakh"), (1000, "Thousand")):
        q, n = divmod(n, div)
        if q:
            out.append((words_in(q) if q > 99 else _w99(q)) + " " + name)
    if n:
        out.append(_w999(n))
    return " ".join(out)
def amount_words(x):
    v = round(float(x or 0) + 1e-9, 2)
    r, p = int(v), int(round((v - int(v)) * 100))
    return "INR " + words_in(r) + (f" and {words_in(p)} paise" if p else "") + " Only"

def tax_calc(b):
    """(rate, igst?, taxable, half/igst amount, total tax, grand total)"""
    mode = tax_mode(b.get("tax")); rate = TAX_RATE.get(mode, 0)
    taxable = num(b.get("amount"))
    comp = state_of(cfg("GSTIN"), HOME_STATE)[0] or HOME_STATE
    buyer = b.get("buyer_state") or comp
    igst = buyer != comp
    tax = round(taxable * rate / 100, 2)
    grand = taxable + (tax if mode.startswith("FCM") else 0)
    return rate, igst, taxable, tax, grand

def fmt_d(x):
    try:
        return dt.date.fromisoformat(str(x)).strftime("%d-%b-%y")
    except ValueError:
        return str(x or "")

# ---- chhoti key-value jagah (online: Supabase special row, laptop: settings) ----
def kv_get(key):
    sb = _sb()
    if sb:
        import requests
        r = requests.get(sb[0] + f"/rest/v1/{SB_TABLE}?select=data&lr_no=eq.{key}", headers=sb[1], timeout=20)
        _chk(r)
        rows = r.json()
        return rows[0]["data"] if rows else ""
    with db() as c:
        r = c.execute("select v from settings where k=?", (key,)).fetchone()
    return r[0] if r and r[0] else ""

def kv_set(key, val):
    sb = _sb()
    if sb:
        import requests
        h = dict(sb[1]); h["Prefer"] = "resolution=merge-duplicates"
        r = requests.post(sb[0] + f"/rest/v1/{SB_TABLE}?on_conflict=lr_no", headers=h, timeout=20,
                          json={"lr_no": key, "data": val, "updated": "2000-01-01T00:00:00Z"})
        _chk(r)
        return
    with db() as c:
        c.execute("insert or replace into settings values(?,?)", (key, val))

PARTY_KEY = "__BILL_PARTIES__"
def bill_parties():
    try:
        return json.loads(kv_get(PARTY_KEY) or "{}")
    except Exception:
        return {}

def bill_party_save(name, addr, gstin, state, tax):
    p = bill_parties()
    if _party_put(p, name, addr, gstin, state, tax):
        _party_write(p)

def bill_party_delete(key):
    p = bill_parties()
    if p.pop(key, None) is not None:
        _party_write(p)

def bill_numbers(skip_lr=None, rows=None):
    out = {}
    try:
        for x in (rows if rows is not None else lr_all(True)):
            b = x.get("bill") or {}
            if b.get("inv_no") and _norm_no(x["lr_no"]) != _norm_no(skip_lr):
                out[_norm_no(b["inv_no"])] = x["lr_no"]
    except Exception:
        pass
    return out

def next_bill_no():
    return _next_no("BILL_PREFIX", "BILL_START", 3, list(bill_numbers()))

def lr_line(d):
    """Ek LR se bill ki ek line: LR no, description, quantity, amount."""
    w_, u_ = parse_wt(wtxt(d, "cweight"))
    m = re.search(r"\d+(?:\.\d+)?", w_)
    qty = f"{m.group(0)} {u_}" if m and u_ in ("MT", "KG") else "1 Fixed"
    ex_ = round(num(d.get("addl")) - num(d.get("discount")), 2)   # Additional Charges - Discount
    descr = f"{d.get('consignor', '')} {d.get('frm', '')} TO {d.get('consignee', '')} {d.get('to', '')}"
    if num(d.get("addl")):
        descr += f" (ADDITIONAL CHARGES RS {num(d['addl']):g})"
    if num(d.get("discount")):
        descr += f" (DISCOUNT RS {num(d['discount']):g})"
    return {"lr_no": str(d.get("lr_no", "")), "extra": ex_, "descr": re.sub(r"\s+", " ", descr).strip().upper(), "qty": qty,
            "rate": str(d.get("rate", "") or ""),
            "runit": d.get("runit") if (d.get("runit") in ("MT", "KG", "FIXED") and num(d.get("rate"))) else "FIXED",
            "amount": f"{lr_total(d):.2f}".rstrip("0").rstrip(".") if lr_total(d) else ""}

RATE_UNITS = {"MT": "Per MT", "KG": "Per KG", "FIXED": "Fixed"}

def rate_txt(x):
    """Bill par rate: jaise '850.00/MT' ya '2.50/KG'; rate na ho to khaali."""
    r = num(x.get("rate"))
    if not r:
        return ""
    u = str(x.get("runit") or "").upper()
    return inr(r) + (f"/{u}" if u in ("MT", "KG") else "")

def rate_amount(qty, rate, unit):
    """Quantity x Rate (MT/KG badal kar). Fixed ho to rate hi amount. Na bane to None."""
    r = num(rate)
    if not r:
        return None
    unit = str(unit or "").upper()
    if unit == "FIXED":
        return round(r, 2)
    m = re.match(r"\s*([\d,]*\.?\d+)\s*([A-Za-z]*)", str(qty or ""))
    if not m:
        return None
    q = float(m.group(1).replace(",", "")); qu = m.group(2).upper()
    if qu == "MT" and unit == "KG":
        q *= 1000
    elif qu == "KG" and unit == "MT":
        q /= 1000
    return round(q * r, 2)

def bill_lines(d, b):
    """Bill ki saari lines (purane ek-LR wale bill ke liye bhi)."""
    ls = [x for x in (b.get("lines") or []) if isinstance(x, dict)]
    if ls:
        return ls
    return [{"lr_no": str(d.get("lr_no", "")), "descr": b.get("descr", ""), "qty": b.get("qty", ""),
             "rate": b.get("rate", ""), "runit": b.get("runit", ""), "amount": b.get("amount", "")}]

def qty_total(lines):
    """Sab line ka unit ek ho to jod (jaise 3 Fixed), warna khaali."""
    tot, unit = 0.0, None
    for ln in lines:
        m = re.match(r"\s*([\d,]*\.?\d+)\s*(.*)$", str(ln.get("qty", "") or ""))
        if not m:
            return ""
        u = m.group(2).strip().upper()
        if unit is None:
            unit = u
        elif u != unit:
            return ""
        tot += float(m.group(1).replace(",", ""))
    if unit is None:
        return ""
    u0 = next((re.match(r"\s*[\d,.]+\s*(.*)$", str(l.get("qty"))).group(1).strip() for l in lines), unit)
    return f"{tot:g} {u0}"

def _bill_defaults_lr(d):
    """LR se bill ke shuru ke details."""
    ln = lr_line(d)
    qty, descr = ln["qty"], ln["descr"]
    return {"lines": [ln], "lrs": [str(d.get("lr_no", ""))], "inv_no": next_bill_no(), "inv_date": str(dt.date.today()), "bill_to": "Consignor",
            "buyer": d.get("consignor", ""), "ship_same": True, "shipto": d.get("consignee", ""),
            "dn": d.get("lr_no", ""), "dn_date": str(d.get("date", "")), "disp_doc": d.get("lr_no", ""),
            "through": "BY TRUCK", "dest": d.get("to", ""), "vehicle": d.get("truck", ""),
            "ref": "", "order": "", "other": "", "lading": "", "remarks": "",
            "descr": descr, "hsn": "996791", "qty": qty,
            "amount": ln["amount"], "sign": True}

def bill_defaults(d, *a, **k):
    """LR se bill ke shuru ke details (bina LR ho to sab khaali)."""
    b = _bill_defaults_lr(d, *a, **k)
    if is_nolr(d):
        if str(b.get("inv_no", "")).startswith(NOLR_PRE):   # bill no. LR no. se banta tha - bina LR mein naya number
            try:
                _u = {str((x.get("bill") or {}).get("inv_no", "")).strip().upper() for x in lr_all(True)}
            except Exception:
                _u = set()
            _n = 1
            while f"B-{_n}" in _u:
                _n += 1
            b["inv_no"] = f"B-{_n}"
        for k_ in ("buyer", "shipto", "dn", "disp_doc", "through", "dest", "vehicle", "descr", "qty", "amount", "rate", "lading"):
            if k_ in b:
                b[k_] = ""
        if "bill_to" in b:
            b["bill_to"] = "Doosri party"
        b["lines"] = [{"lr_no": d["lr_no"], "descr": "", "qty": "", "rate": "", "runit": "FIXED", "amount": ""}]
        b["lrs"] = [d["lr_no"]]
    return b

def _rupee(c, x, y, sz):
    """Rupee ka nishaan (Helvetica mein nahi hota), x,y = baseline ka baayan kona."""
    w = sz * 0.55; t = y + sz * 0.70
    c.setLineWidth(sz * 0.07); c.setStrokeColorRGB(0, 0, 0)
    c.line(x, t, x + w, t); c.line(x, t - sz * 0.22, x + w, t - sz * 0.22)
    p = c.beginPath(); p.moveTo(x, t); p.curveTo(x + w * 0.95, t, x + w * 0.95, t - sz * 0.42, x, t - sz * 0.42)
    c.drawPath(p, stroke=1, fill=0)
    c.line(x, t - sz * 0.42, x + w * 0.8, y)
    return w + sz * 0.25

BANK_FIELDS = [("BANK_HOLDER", "A/c Holder (bank khate ka naam)", ""), ("BANK_NAME", "Bank ka naam", ""), ("BANK_AC", "Bank A/c No.", ""),
               ("BANK_BRANCH", "Bank Branch", ""), ("BANK_IFSC", "IFSC Code", "")]

def bank_details():
    return [(lab, cfg(k, dflt).strip()) for (k, _l, dflt), lab in zip(BANK_FIELDS, ("A/c Holder", "Bank Name", "A/c No.", "Branch", "IFSC Code"))
            if cfg(k, dflt).strip()]

def make_bill_pdf(d, b):
    """Tax Invoice - halke neele patte (colourful), A4."""
    from reportlab.lib.utils import simpleSplit, ImageReader
    from reportlab.pdfbase.pdfmetrics import stringWidth
    W, H = 595.0, 842.0
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H))
    c.setTitle(f"Invoice {b.get('inv_no', '')}")
    BLUE, BLUE2, LINE = (0.78, 0.91, 0.96), (0.60, 0.82, 0.93), (0.18, 0.33, 0.47)
    NAVY, ORANGE, BLACK = (0.04, 0.22, 0.42), (0.05, 0.12, 0.27), (0, 0, 0)   # company naam logo ke gehre neele rang mein
    B, R = "Helvetica-Bold", "Helvetica"
    X0, X1 = 16.0, 579.0
    XR = 352.0   # daayein khane ki shuruat
    Y = lambda y: H - y

    def T(x, y, s, sz=7.5, f=B, al="l", maxw=None, col=BLACK):
        s = str(s or "")
        if not s:
            return
        while maxw and stringWidth(s, f, sz) > maxw and sz > 4:
            sz -= 0.25
        c.setFillColorRGB(*col); c.setFont(f, sz)
        {"l": c.drawString, "c": c.drawCentredString, "r": c.drawRightString}[al](x, Y(y), s)
    def KV(x, y, k, v, maxw=200, sz=7.5):
        """'Label: value' - label neela, value kaala."""
        k = k + ":"
        T(x, y, k, sz, B, col=NAVY)
        T(x + stringWidth(k, B, sz) + 4, y, v, sz, B, maxw=max(20, maxw - stringWidth(k, B, sz) - 4))
    def L(x1, y1, x2, y2, w=0.6):
        c.setStrokeColorRGB(*LINE); c.setLineWidth(w); c.line(x1, Y(y1), x2, Y(y2))
    def BAND(y1, y2, col=BLUE, x1=X0, x2=X1):
        c.setFillColorRGB(*col); c.rect(x1, Y(y2), x2 - x1, y2 - y1, stroke=0, fill=1)
    def wrap(s, f, sz, w):
        out = []
        for part in str(s or "").split("\n"):
            out += simpleSplit(part, f, sz, w) or [""]
        return out

    COMPANY = cfg("COMPANY_NAME", "Your Transport Company")
    cg = str(cfg("GSTIN")).strip().upper()
    ccode, cstate = state_of(cg, HOME_STATE)
    rate, igst, taxable, tax, grand = tax_calc(b)
    mode = tax_mode(b.get("tax"))
    blines = bill_lines(d, b)
    lrs = b.get("lrs") or [str(d.get("lr_no", ""))]
    copies = [x.strip().upper() for x in str(cfg("BILL_COPIES", "ORIGINAL FOR RECIPIENT")).split(",") if x.strip()] or [""]

    for COPY in copies:
        c.setFillColorRGB(1, 1, 1); c.rect(0, 0, W, H, stroke=0, fill=1)
        BAND(10, 14)
        if COPY:
            T(X1, 24, f"({COPY})", 7.5, B, "r")
        T(W / 2, 33, "INVOICE", 10, B, "c", col=NAVY)

        # ---------- company patti ----------
        BAND(38, 106)
        if os.path.exists(LOGO):
            try:
                c.drawImage(ImageReader(LOGO), X0 + 6, Y(100), 88, 56, preserveAspectRatio=True, anchor="c", mask="auto")
            except Exception:
                pass
        T(W / 2 + 42, 64, COMPANY.upper(), 25, B, "c", maxw=X1 - X0 - 112, col=ORANGE)   # bada naam
        yy = 77
        for ln in wrap(cfg("COMPANY_ADDRESS").upper().replace("\n", ", "), B, 7.5, 420)[:2]:
            T(W / 2 + 42, yy, ln, 7.5, B, "c", maxw=440); yy += 9
        mob = ", ".join(m.strip() for m in str(cfg("MOBILES")).split(",") if m.strip())
        info = "  |  ".join(x for x in (f"Mob: {mob}" if mob else "", cfg("EMAIL"), f"PAN: {cg[2:12]}" if len(cg) == 15 else "") if x)
        if info:
            T(W / 2 + 42, min(yy, 102), info, 7, B, "c", maxw=440)
        BAND(106, 119, BLUE2)
        T(W / 2, 115.5, f"GSTIN/UIN: {cg}" + (f"      State Name: {cstate}, Code: {ccode}" if cstate else ""), 8, B, "c")
        L(X0, 106, X1, 106); L(X0, 119, X1, 119)

        # ---------- Buyer + Invoice ki details ----------
        def party(y0, label, name, addr, gstin, scode, with_gst=True):
            T(X0 + 6, y0, label, 7.5, B, col=NAVY)
            yv = y0 + 10
            T(X0 + 6, yv, str(name or "").upper(), 8, B, maxw=XR - X0 - 16); yv += 9.5
            for ln in wrap(str(addr or "").upper(), B, 7.2, XR - X0 - 16)[:4]:
                T(X0 + 6, yv, ln, 7.2, B); yv += 9
            sname = GST_STATES.get(scode or "", "")
            if sname:
                T(X0 + 6, yv, f"State Name: {sname}   Code: {scode}", 7.2, B); yv += 9
            if gstin and with_gst:
                KV(X0 + 6, yv, "GSTIN/UIN", gstin, 300, 7.2); yv += 9
            return yv
        y0 = 129
        ly = party(y0, "Buyer (Bill to)", b.get("buyer"), b.get("buyer_addr"), b.get("buyer_gstin"), b.get("buyer_state"))
        lrs = [x for x in (lr_show(x) for x in lrs) if x]   # bina LR wale bill mein LR No khaali
        lr_txt = ", ".join(lrs) if len(lrs) <= 4 else f"{lrs[0]} ... {lrs[-1]} ({len(lrs)} LR)"
        ry = y0
        for k, v in (("Invoice No.", b.get("inv_no")), ("Dated", fmt_d(b.get("inv_date"))), ("LR No.", lr_txt),
                     ("Buyer's Order No.", b.get("order")), ("Reference No. & Date.", b.get("ref"))):
            KV(XR, ry, k, v, X1 - XR - 6); ry += 10
        y1 = max(ly, ry) + 2
        L(X0, y1, X1, y1); L(XR - 8, 119, XR - 8, y1)

        # ---------- Consignee (neeli patti) ----------
        if b.get("ship_same", True):
            sn, sa, sg, ss_ = b.get("buyer"), b.get("buyer_addr"), b.get("buyer_gstin"), b.get("buyer_state")
        else:
            sn, sa, sg, ss_ = b.get("shipto"), b.get("ship_addr"), b.get("ship_gstin"), b.get("ship_state")
        h2 = 10 + 9.5 + 9 * len(wrap(str(sa or "").upper(), B, 7.2, XR - X0 - 16)[:4]) + (9 if GST_STATES.get(ss_ or "") else 0) + 6
        BAND(y1, y1 + h2)
        party(y1 + 10, "Consignee (Ship to)", sn, sa, sg, ss_, with_gst=False)
        if sg:
            KV(XR, y1 + 10, "GSTIN/UIN", sg, X1 - XR - 6)
        y2 = y1 + h2
        L(X0, y2, X1, y2)

        # ---------- Dispatch ----------
        left = (("Delivery Note", b.get("dn")), ("Delivery Note Date", fmt_d(b.get("dn_date"))), ("Dispatch Doc No.", b.get("disp_doc")),
                ("Dispatched through", b.get("through")))
        right = (("Destination", b.get("dest")), ("Motor Vehicle No.", b.get("vehicle")), ("Bill of Lading/LR-RR No.", b.get("lading")),
                 ("Other References", b.get("other")))
        yy = y2 + 10
        for (k1, v1), (k2, v2) in zip(left, right):
            KV(X0 + 6, yy, k1, v1, XR - X0 - 16); KV(XR, yy, k2, v2, X1 - XR - 6); yy += 10
        y3 = yy
        L(X0, y3, X1, y3)

        # ---------- Bill QR ----------
        QS = 92.0 if len(blines) <= 12 else 64.0   # bahut LR hon to QR chhota, items ko jagah
        XB = X0 + 150          # bank details yahan se (QR ke baju mein)
        XQ = X1 - QS - 12      # QR yahan se
        if os.path.exists(UPI):   # PhonePe / UPI Scan & Pay QR
            us = QS - 4
            T(X0 + 6, y3 + 16, "Scan & Pay", 9, B, col=NAVY); T(X0 + 6, y3 + 27, "(UPI)", 8, B, col=NAVY)
            try:
                c.drawImage(ImageReader(UPI), XB - us - 6, Y(y3 + 4 + us), us, us, preserveAspectRatio=True, anchor="c")
            except Exception:
                pass
        bank = bank_details()
        bh = 0
        if bank:
            # bank details alag rang mein highlight: halka peela dabba, orange heading, value gehre laal bold
            HL, HEAD, VAL, BS = (0.95, 0.97, 1.0), (0.05, 0.12, 0.27), (0, 0, 0), 7.8
            bw = XQ - XB - 18
            rows = []
            for k, v in bank:
                if k == "Branch":
                    rows.append(("Branch:", None))
                    rows += [(None, ln) for ln in wrap(v.upper(), B, BS, bw)[:4]]
                else:
                    rows.append((k, v.upper() if k != "Bank Name" else v))
            bh = 30 + 10 * len(rows)
            BAND(y3 + 1, y3 + bh - 2, HL, XB + 1, XQ - 7)
            BAND(y3 + 4, y3 + 19, HEAD, XB + 1, XQ - 7)
            T(XB + 6, y3 + 15, "COMPANY'S BANK DETAILS", 9, B, col=(1, 1, 1))
            yb = y3 + 31
            for k, v in rows:
                if v is None:
                    T(XB + 6, yb, k, BS, B, col=NAVY)
                elif k is None:
                    T(XB + 6, yb, v, BS, B, col=VAL)
                else:
                    T(XB + 6, yb, k + ":", BS, B, col=NAVY)
                    kw = stringWidth(k + ":", B, BS) + 4
                    T(XB + 6 + kw, yb, v, BS + (0.6 if k in ("A/c No.", "IFSC Code") else 0), B, col=VAL, maxw=bw - kw)
                yb += 10
            L(XB, y3, XB, y3 + max(QS + 8, bh)); L(XQ - 6, y3, XQ - 6, y3 + max(QS + 8, bh))
        try:
            _draw_qr(c, bill_qr_payload(d, b), X1 - QS - 4, y3 + 4, QS - 10, H)
            T(X1 - QS / 2 - 9, y3 + QS + 4, "Scan to view invoice", 6.5, B, "c", col=NAVY)
        except Exception:
            pass
        y4 = y3 + max(QS + 8, bh)

        # ---------- neeche se upar: footer, sign, declaration, remarks/bank, tax, words, total ----------
        FOOT = 830.0
        BAND(FOOT - 12, FOOT); T(W / 2, FOOT - 3.5, "This is a Computer Generated Invoice", 8, B, "c", col=NAVY)
        has_stamp = os.path.exists(STAMP)
        s_top = FOOT - 12 - (74 if has_stamp else 60)
        L(X0, s_top, X1, s_top); L(W / 2, s_top, W / 2, FOOT - 12)
        T(X0 + 6, s_top + 11, "Customer's Seal and Signature", 7.5, B, col=NAVY)
        T(X1 - 6, s_top + 11, f"for {COMPANY.upper()}", 7.5, B, "r", maxw=W / 2 - 20, col=ORANGE)
        if b.get("sign", True):   # gol stamp, uske upar sign - LR jaisa
            for path_, x_, y_, w_, h_ in ((STAMP, X1 - 92, s_top + 60, 50, 46), (SIGN, X1 - 120, s_top + 54, 106, 34)):
                if os.path.exists(path_):
                    try:
                        c.drawImage(ImageReader(path_), x_, Y(y_), w_, h_, preserveAspectRatio=True, anchor="c", mask="auto")
                    except Exception:
                        pass
        T(X1 - 6, FOOT - 15, "Authorised Signatory", 7.5, B, "r", col=NAVY)
        d_top = s_top - 24
        T(X0 + 6, d_top + 9, "Declaration", 7.5, B, col=NAVY)
        T(X0 + 6, d_top + 19, "We declare that this invoice shows the actual price of the services described and that all particulars are true and correct.", 7, B, maxw=X1 - X0 - 12)
        bank = []   # bank details ab QR ke baju mein
        rem = re.sub(r"\s+", " ", str(b.get("remarks", "") or "")).strip()
        rb_h = 0
        if bank or rem:
            rl = wrap(rem.upper(), B, 7, X1 - X0 - 20)[:3] if rem else []
            rb_h = 14 + 9 * max(len(bank), len(rl), 1) + 4
            rb_top = d_top - rb_h
            L(X0, d_top, X1, d_top)
            if rem:
                T(X0 + 6, rb_top + 10, "Remarks", 7.5, B, col=NAVY)
                for k_, ln in enumerate(rl):
                    T(X0 + 6, rb_top + 20 + 9 * k_, ln, 7, B)
            if bank:
                T(XR, rb_top + 10, "Company's Bank Details", 7.5, B, col=NAVY)
                for k_, (k, v) in enumerate(bank):
                    KV(XR, rb_top + 20 + 9 * k_, k, v, X1 - XR - 6, 7)
            d_top = rb_top
        L(X0, d_top, X1, d_top)
        # tax analysis
        tx_top = d_top
        if mode != "NONE":
            th = 13 + 22 + 12 + 12 + 13 + (11 if mode.startswith("RCM") else 0)
            tx_top = d_top - th
            yt = tx_top
            BAND(yt, yt + 13); T(W / 2, yt + 9.5, "Tax Analysis", 8, B, "c", col=NAVY); L(X0, yt + 13, X1, yt + 13)
            yh = yt + 13
            if igst:
                cols = [X0, 300, 380, 430, 505, X1]
                heads = [("HSN/SAC", 0, 1), ("Taxable Value", 1, 2), ("IGST", 2, 4), ("Total Tax Amount", 4, 5)]
            else:
                cols = [X0, 250, 320, 355, 415, 450, 510, X1]
                heads = [("HSN/SAC", 0, 1), ("Taxable Value", 1, 2), ("CGST", 2, 4), ("SGST/UTGST", 4, 6), ("Total Tax Amount", 6, 7)]
            BAND(yh, yh + 22, (0.88, 0.95, 0.98))
            for lab, a_, b_ in heads:
                mid = (cols[a_] + cols[b_]) / 2
                if b_ - a_ == 2:
                    T(mid, yh + 9, lab, 7.3, B, "c", col=NAVY); L(cols[a_], yh + 11, cols[b_], yh + 11)
                    T((cols[a_] + cols[a_ + 1]) / 2, yh + 19, "Rate", 6.8, B, "c", col=NAVY)
                    T((cols[a_ + 1] + cols[b_]) / 2, yh + 19, "Amount", 6.8, B, "c", col=NAVY)
                else:
                    T(mid, yh + 14, lab, 7.3, B, "c", col=NAVY)
            half = round(tax / 2, 2); other = round(tax - half, 2)
            r1, r2 = yh + 22, yh + 34
            L(X0, r1, X1, r1); L(X0, r2, X1, r2); L(X0, r2 + 12, X1, r2 + 12)
            for xv in cols[1:-1]:
                L(xv, yh + (11 if xv in (cols[3],) or (not igst and xv == cols[5]) else 0), xv, r2 + 12)
            T(X0 + 6, r1 + 9, b.get("hsn"), 7.3, B)
            vals = ([inr(taxable), f"{rate:g}%", inr(tax), inr(tax)] if igst else
                    [inr(taxable), f"{rate / 2:g}%", inr(half), f"{rate / 2:g}%", inr(other), inr(tax)])
            for k_, v in enumerate(vals):
                T(cols[k_ + 2] - 4, r1 + 9, v, 7.3, B, "r")
            T(cols[1] - 6, r2 + 9, "Total", 7.5, B, "r")
            tvals = ([inr(taxable), "", inr(tax), inr(tax)] if igst else [inr(taxable), "", inr(half), "", inr(other), inr(tax)])
            for k_, v in enumerate(tvals):
                T(cols[k_ + 2] - 4, r2 + 9, v, 7.5, B, "r")
            yw = r2 + 12
            BAND(yw, yw + 13); L(X0, yw + 13, X1, yw + 13)
            KV(X0 + 6, yw + 9.5, "Tax Amount (in words)", amount_words(tax), X1 - X0 - 12, 7.5)
            if mode.startswith("RCM"):
                T(X0 + 6, yw + 22, "Amount of tax subject to Reverse Charge: Yes", 7.3, B, col=NAVY)
            L(X0, tx_top, X1, tx_top)
        # amount in words
        aw_top = tx_top - 14
        BAND(aw_top, tx_top); L(X0, aw_top, X1, aw_top)
        KV(X0 + 6, aw_top + 10, "Amount Chargeable (in words)", amount_words(grand), X1 - X0 - 60, 7.5)
        T(X1 - 6, aw_top + 10, "E. & O.E", 7.3, "Helvetica-BoldOblique", "r")
        tot_b, tot_t = aw_top, aw_top - 16

        # ---------- items ----------
        CX = [X0, 36, 104, 336, 384, 436, 500, X1]
        ih = y4 + 22
        BAND(y4, ih); L(X0, y4, X1, y4); L(X0, ih, X1, ih)
        for k_, (lab, a_) in enumerate((("Sl", 0), ("Bilty No.", 1), ("Description of Services", 2), ("HSN/SAC", 3),
                                         ("Quantity", 4), ("Rate", 5), ("Amount", 6))):
            T((CX[a_] + CX[a_ + 1]) / 2, y4 + 14, lab, 7.5, B, "c", col=NAVY)
        avail = tot_t - ih - 10
        pitch = None
        for fs in (8.5, 8, 7.5, 7, 6.5, 6, 5.5):
            lh = fs + 2.5
            wraps = [wrap(str(x.get("descr", "")).upper(), B, fs, CX[3] - CX[2] - 10)[:7] for x in blines]
            need = sum(max(1, len(w)) * lh + 4 for w in wraps)
            if need <= avail:
                break
        if need > avail:
            wraps = [w[:1] for w in wraps]; pitch = avail / max(1, len(blines))
        ly = ih + 6 + fs
        for i_, (x, w) in enumerate(zip(blines, wraps)):
            y_ = ly
            T((CX[0] + CX[1]) / 2, y_, str(i_ + 1), min(fs, 8), B, "c")
            T(CX[1] + 3, y_, lr_show(x.get("lr_no")), min(fs, 8), B, maxw=CX[2] - CX[1] - 5)
            for ln in (w or [""]):
                T(CX[2] + 5, ly, ln, fs, B); ly += lh
            T((CX[3] + CX[4]) / 2, y_, b.get("hsn"), min(fs, 8), B, "c", maxw=CX[4] - CX[3] - 4)
            T((CX[4] + CX[5]) / 2, y_, x.get("qty"), min(fs, 8), B, "c", maxw=CX[5] - CX[4] - 4)
            T((CX[5] + CX[6]) / 2, y_, rate_txt(x), min(fs, 8), B, "c", maxw=CX[6] - CX[5] - 4)
            T(X1 - 5, y_, inr(num(x.get("amount"))), fs, B, "r", maxw=X1 - CX[6] - 8)
            ly += 4
            if pitch:
                ly = y_ + pitch
        L(X0, tot_t, X1, tot_t)
        for xv in CX[1:-1]:
            L(xv, y4, xv, tot_b)
        T(CX[3] - 6, tot_t + 11, "Total", 8, B, "r", col=NAVY)
        T((CX[4] + CX[5]) / 2, tot_t + 11, qty_total(blines) if len(blines) > 1 else b.get("qty"), 8, B, "c", maxw=CX[5] - CX[4] - 4)
        gs = inr(grand); gsz = 9.5
        while stringWidth(gs, B, gsz) + gsz + 8 > X1 - CX[6] - 6 and gsz > 6:
            gsz -= 0.5
        gw = stringWidth(gs, B, gsz)
        T(X1 - 5, tot_t + 11.5, gs, gsz, B, "r")
        _rupee(c, X1 - 5 - gw - gsz, Y(tot_t + 11.5), gsz - 1)

        # bahar ka border
        c.setStrokeColorRGB(*LINE); c.setLineWidth(1.0); c.rect(X0, Y(FOOT), X1 - X0, FOOT - 38)
        c.showPage()
    c.save()
    return fit_a4(buf.getvalue(), landscape=False)   # A4 page par, kinaron se andar

# ---- Bill ka QR: scan karne par yahi bill khulta hai (LR wale QR jaisa) ----
_BF = ["inv_no", "inv_date", "buyer", "buyer_addr", "buyer_gstin", "buyer_state", "ship_same", "shipto", "ship_addr",
       "ship_gstin", "ship_state", "dn", "dn_date", "disp_doc", "through", "dest", "vehicle", "ref", "order", "other",
       "lading", "descr", "hsn", "qty", "amount", "tax", "sign", "rate", "runit"]

def bill_token(d, b, addr_max=None):
    vals = []
    for k in _BF:
        v = b.get(k, "")
        if k in ("ship_same", "sign"):
            v = "1" if v in (True, "1", None) or (k == "ship_same" and v == "") else "0"
        v = _clean(v)
        if addr_max and k in ("buyer_addr", "ship_addr"):
            v = v[:addr_max]
        vals.append(v)
    ls = b.get("lines") or []
    if len(ls) > 1:   # kai LR wala bill: lines bhi (description chhoti)
        vals.append("\x1e".join("\x1d".join(_clean(x.get(k, ""))[:70 if k == "descr" else 40] for k in ("lr_no", "descr", "qty", "amount", "rate", "runit")) for x in ls))
    raw = ("\x1f".join([_clean(d.get("lr_no", ""))] + vals)).encode("utf-8")
    co = zlib.compressobj(9, zlib.DEFLATED, -15)
    comp = co.compress(raw) + co.flush()
    sig = hmac.new(_qr_secret() + b"/bill", comp, hashlib.sha256).digest()[:6]
    return base64.urlsafe_b64encode(sig + comp).decode().rstrip("=")

def bill_from_token(tok):
    raw = base64.urlsafe_b64decode(tok + "=" * (-len(tok) % 4))
    sig, comp = raw[:6], raw[6:]
    if not hmac.compare_digest(sig, hmac.new(_qr_secret() + b"/bill", comp, hashlib.sha256).digest()[:6]):
        raise ValueError("signature galat")
    p = zlib.decompressobj(-15).decompress(comp, 20000).decode("utf-8").split("\x1f")
    d = {"lr_no": p[0]}
    b = {k: (p[i + 1] if i + 1 < len(p) else "") for i, k in enumerate(_BF)}
    b["ship_same"] = b["ship_same"] != "0"; b["sign"] = b["sign"] != "0"
    if len(p) > len(_BF) + 1 and p[len(_BF) + 1]:
        b["lines"] = [dict(zip(("lr_no", "descr", "qty", "amount", "rate", "runit"), x.split("\x1d"))) for x in p[len(_BF) + 1].split("\x1e")]
    return d, b

def bill_qr_payload(d, b):
    """APP_URL ho to bill kholne ka link, warna bill ki details ka text."""
    base = _app_url()
    if len(b.get("lrs") or []) > 12:   # bahut LR: chhota QR, isliye link ki jagah chhota text
        base = ""
    if base:
        if not base.startswith("http"):
            base = "https://" + base
        url = base + "/?bill=" + bill_token(d, b)
        if len(url) > 420:   # QR chhota aur aasaani se scan hone layak rahe
            url = base + "/?bill=" + bill_token(d, b, addr_max=60)
        if len(url) > 560:   # bahut saari LR: link ki jagah details ka text (QR saaf scan ho)
            base = ""
        if base:
            return url
    rate, igst, taxable, tax, grand = tax_calc(b)
    rows = [("Invoice", b.get("inv_no")), ("Date", fmt_d(b.get("inv_date"))), ("Party", b.get("buyer")),
            ("GSTIN", b.get("buyer_gstin")),
            ("LR", (lambda l: ", ".join(l) if len(l) <= 5 else f"{l[0]} ... {l[-1]} ({len(l)} LR)")([x for x in (lr_show(x) for x in (b.get("lrs") or [d.get("lr_no", "")])) if x])),
            ("Truck", b.get("vehicle") if len(b.get("lrs") or []) <= 5 else ""),
            ("Amount", "Rs " + inr(grand)), ("From", cfg("COMPANY_NAME"))]
    return "\n".join(f"{k}: {v}" for k, v in rows if v)

def _draw_qr(c, text, x, ytop, size, H):
    mat = qr_matrix(text); n = len(mat); cq = size / n
    c.setFillColorRGB(1, 1, 1); c.rect(x - 2, H - ytop - size - 2, size + 4, size + 4, stroke=0, fill=1)   # safed patti taaki scan ho
    c.setFillColorRGB(0, 0, 0)
    for r_, row_ in enumerate(mat):
        for k_, v_ in enumerate(row_):
            if v_:
                c.rect(x + k_ * cq, H - (ytop + (r_ + 1) * cq), cq + 0.1, cq + 0.1, stroke=0, fill=1)

def bill_pdf_name(d, b):
    s = re.sub(r"[^A-Za-z0-9 ._-]+", " ", f"Bill {b.get('inv_no', '')} {b.get('buyer', '')}" + (f" LR {d.get('lr_no', '')}" if lr_show(d.get("lr_no")) else ""))
    return re.sub(r"\s+", "_", s.strip())[:120] + ".pdf"

def save_bill_print_cb(d, b):
    if save_bill(d, b):
        st.session_state["do_print_bill"] = True

def save_bill(d, b, auto=False):
    """Bill ko usi LR ke saath save karta hai, aur party ke details yaad rakhta hai."""
    ss = st.session_state
    if not str(b.get("inv_no", "")).strip():
        ss["bmsg"] = ("error", "Invoice No zaroori hai."); return False
    if not str(b.get("buyer", "")).strip():
        ss["bmsg"] = ("error", "Buyer (Bill to) ka naam zaroori hai."); return False
    used = bill_numbers(skip_lr=d["lr_no"])
    if _norm_no(b["inv_no"]) in used:
        ss["bmsg"] = ("error", f"Invoice No {b['inv_no']} pehle se LR {used[_norm_no(b['inv_no'])]} ke bill mein hai. Bill save nahi hua.")
        return False
    try:
        lrs = [x for x in (b.get("lrs") or [d["lr_no"]]) if x]
        prev = ((lr_get(d["lr_no"]) or {}).get("bill") or {}).get("lrs") or []
        for o in lrs[1:]:   # pakka karo ki ye LR kisi aur bill mein na ho
            od = lr_get(o) or {}
            bi = od.get("billed_in") or {}
            if od.get("bill") or (bi and _norm_no(bi.get("lr")) != _norm_no(d["lr_no"])):
                ss["bmsg"] = ("error", f"LR {o} pehle se doosre bill ({(od.get('bill') or bi).get('inv_no')}) mein hai. Bill save nahi hua.")
                return False
        nd = dict(d); nd["bill"] = b; nd["billed_in"] = None
        lr_save(nd)
        for o in lrs[1:]:
            od = lr_get(o)
            if od:
                od = dict(od); od["billed_in"] = {"inv_no": b["inv_no"], "lr": d["lr_no"]}; lr_save(od)
        for o in prev:   # bill se hatai gayi LR ka link hatao
            if o not in lrs and _norm_no(o) != _norm_no(d["lr_no"]):
                od = lr_get(o)
                if od and od.get("billed_in"):
                    od = dict(od); od["billed_in"] = None; lr_save(od)
        bill_party_save(b["buyer"], b.get("buyer_addr", ""), b.get("buyer_gstin", ""), b.get("buyer_state", ""), b.get("tax", "NONE"))
        if not b.get("ship_same", True):
            old = party_find(b.get("shipto", ""), b.get("ship_gstin", "")) or {}
            bill_party_save(b.get("shipto", ""), b.get("ship_addr", ""), b.get("ship_gstin", ""), b.get("ship_state", ""), old.get("tax", "NONE"))
        ss["bmsg"] = ("success", f"Bill {b['inv_no']} " + ("(bina LR)" if is_nolr(d) else f"(LR {', '.join(lrs)})") + " save ho gaya.")
        if is_nolr(d):
            ss["_nolr_next"] = d["lr_no"]; ss.pop("b_nolr_new", None)   # agli baar yahi bill chuna rahe
        return True
    except Exception as e:
        ss["bmsg"] = ("error", f"Bill save nahi hua: {e}")
        return False

def open_bill_cb(lr_no):
    bi = (lr_get(lr_no) or {}).get("billed_in") or {}
    if bi.get("lr"):
        lr_no = bi["lr"]   # ye LR kisi aur LR ke bill mein hai - wahi bill kholo
    st.session_state["bill_lr"] = lr_no
    st.session_state["b_for"] = None
    st.session_state["page"] = "🧾 Bill"

def bill_from_form_cb(d):
    """Naya LR page se: LR save karke uska bill kholo."""
    ss = st.session_state
    if not (_norm_no(d.get("lr_no")) in lr_numbers() and _norm_no(ss.get("edit_lr")) == _norm_no(d.get("lr_no"))):
        if not save_current(d):
            return
    open_bill_cb(d["lr_no"])

def _fill_party(prefix):
    """Party ka naam badla to uske yaad rakhe hue address/GSTIN/tax bhar do."""
    ss = st.session_state
    p = party_find(ss.get("b_buyer" if prefix == "buyer" else "b_shipto", ""))
    if p:
        if p.get("name"):
            ss[f"b_{prefix}" if prefix == "buyer" else "b_shipto"] = p["name"]   # Parties list wala sahi naam
        ss[f"b_{prefix}_addr"] = p.get("addr", ""); ss[f"b_{prefix}_gstin"] = p.get("gstin", "")
        if p.get("state") in GST_STATES:
            ss[f"b_{prefix}_state"] = p["state"]
        if prefix == "buyer" and p.get("tax"):
            ss["b_tax"] = tax_mode(p["tax"])

def _lr_party_into(prefix, d, who):
    """LR ki party (naam + GSTIN + address) bill mein lagao; GST type party list se."""
    ss = st.session_state
    nm, g, ad = d.get(who, ""), _gkey(d.get(who + "_gst")), str(d.get(who + "_addr") or "").strip()
    r = party_find(nm, g) or (party_find(nm) if not g else None) or {}
    g = g or r.get("gstin", "")
    ss["b_buyer" if prefix == "buyer" else "b_shipto"] = nm
    ss[f"b_{prefix}_gstin"] = g; ss[f"b_{prefix}_addr"] = ad or r.get("addr", "")
    code = state_of(g)[0] if g else r.get("state", "")
    ss[f"b_{prefix}_state"] = code if code in GST_STATES else HOME_STATE
    if prefix == "buyer" and r.get("tax"):
        ss["b_tax"] = tax_mode(r["tax"])

def _bill_to_cb(d):
    ss = st.session_state
    if ss.get("b_bill_to") in ("Consignor", "Consignee"):
        _lr_party_into("buyer", d, ss["b_bill_to"].lower())
    else:   # teesri party: naam khaali, naya naam likhein
        for f in ("buyer", "buyer_addr", "buyer_gstin"):
            ss["b_" + f] = ""
        ss["b_tp_pick"] = None

def _set_line_state(x):
    ss = st.session_state; k = str(x.get("lr_no", ""))
    ss[f"bl_d_{k}"] = str(x.get("descr", "") or ""); ss[f"bl_q_{k}"] = str(x.get("qty", "") or "")
    ss[f"bl_a_{k}"] = str(x.get("amount", "") or "")
    ss[f"bl_r_{k}"] = str(x.get("rate", "") or ""); ss[f"bl_x_{k}"] = num(x.get("extra"))
    u = str(x.get("runit") or "").upper()
    if u not in RATE_UNITS:
        m = re.search(r"(MT|KG)\b", str(x.get("qty", "")).upper())
        u = m.group(1) if m else "FIXED"
    ss[f"bl_u_{k}"] = u

def _rate_cb(k):
    """Rate / unit / quantity badla to Amount apne aap: Quantity x Rate."""
    ss = st.session_state
    a = rate_amount(ss.get(f"bl_q_{k}"), ss.get(f"bl_r_{k}"), ss.get(f"bl_u_{k}"))
    if a is not None:
        a += num(ss.get(f"bl_x_{k}"))   # LR ke Additional Charges - Discount
        ss[f"bl_a_{k}"] = f"{a:.2f}".rstrip("0").rstrip(".")

def _more_cb(d, byno):
    """Bill mein LR jodi/hatayi: nayi LR ki line bharo, dispatch details sab LR se."""
    ss = st.session_state
    lrs = [d["lr_no"]] + [x for x in ss.get("b_more", []) if x in byno]
    for k in lrs:
        if f"bl_d_{k}" not in ss:
            _set_line_state(lr_line(byno[k]))
    uniq = lambda vals: ", ".join(dict.fromkeys(v for v in vals if v))
    ss["b_dn"] = ss["b_disp_doc"] = ", ".join(lrs)
    ss["b_vehicle"] = uniq(byno[k].get("truck", "") for k in lrs)
    ss["b_dest"] = uniq(byno[k].get("to", "") for k in lrs)

def _load_bill_state(d):
    ss = st.session_state
    for k_ in [k_ for k_ in list(ss.keys()) if str(k_).startswith(("bl_d_", "bl_q_", "bl_a_", "bl_r_", "bl_u_", "bl_x_", "bl_show_"))]:
        del ss[k_]   # pichhle bill ki lines saaf
    b = dict(bill_defaults(d)); b.update(d.get("bill") or {})
    comp = state_of(cfg("GSTIN"), HOME_STATE)[0] or HOME_STATE
    for k in ("inv_no", "bill_to", "buyer", "shipto", "dn", "disp_doc", "through", "dest", "vehicle",
              "ref", "order", "other", "lading", "descr", "hsn", "qty", "amount", "remarks"):
        ss["b_" + k] = str(b.get(k, "") or "")
    for k, dflt in (("inv_date", dt.date.today()), ("dn_date", None)):
        try:
            ss["b_" + k] = dt.date.fromisoformat(str(b.get(k)))
        except ValueError:
            ss["b_" + k] = dflt or dt.date.today()
    ss["b_ship_same"] = bool(b.get("ship_same", True)); ss["b_sign"] = bool(b.get("sign", True))
    if ss["b_bill_to"] not in ("Consignor", "Consignee", "Doosri party"):
        ss["b_bill_to"] = "Consignor"
    for pre in ("buyer", "ship"):
        src = "buyer" if pre == "buyer" else "ship"
        ss[f"b_{pre}_addr"] = str(b.get(f"{src}_addr", "") or "")
        ss[f"b_{pre}_gstin"] = str(b.get(f"{src}_gstin", "") or "")
        ss[f"b_{pre}_state"] = b.get(f"{src}_state") if b.get(f"{src}_state") in GST_STATES else comp
    ss["b_tax"] = tax_mode(b.get("tax"))
    ls = bill_lines(d, b)
    ss["b_more"] = [str(x.get("lr_no")) for x in ls[1:] if x.get("lr_no")]
    for x in ls:
        _set_line_state(x)
    if not d.get("bill"):   # naya bill: party master se details, GSTIN LR se
        ss["b_bill_to"] = d["gst_by"] if d.get("gst_by") in ("Consignor", "Consignee") else "Consignor"
        _bill_to_cb(d)
        _lr_party_into("ship", d, "consignee")
    ss["b_for"] = d["lr_no"]

def _gst_state_cb(prefix):
    ss = st.session_state
    g = str(ss.get(f"b_{prefix}_gstin", "")).strip().upper()
    ss[f"b_{prefix}_gstin"] = g
    code = state_of(g)[0]
    if code in GST_STATES:
        ss[f"b_{prefix}_state"] = code

def _tp_pick_cb():
    """Teesri party: saved party chuni to naam/address/GSTIN bhar do."""
    ss = st.session_state
    if ss.get("b_tp_pick"):
        ss["b_buyer"] = ss["b_tp_pick"]; _fill_party("buyer")

def _pn_list():
    try:
        return sorted({(p.get("name") or "").strip() for p in bill_parties().values() if (p.get("name") or "").strip()}, key=str.upper)
    except Exception:
        return []

B_MODE_LR, B_MODE_NOLR = "🚚 LR se bill", "📝 Bina LR ka bill (sirf Invoice)"

def _nolr_new_cb():
    st.session_state["b_nolr_new"] = NOLR_PRE + dt.datetime.now().strftime("%Y%m%d%H%M%S%f")
    st.session_state["b_nolr_pick"] = "__new__"; st.session_state["b_for"] = None

def bill_page():
    ss = st.session_state
    try:
        rows_all = lr_all(True)
    except Exception as e:
        st.error(f"Saved LR nahi mil paye: {e}"); return
    nl = {r["lr_no"]: r for r in rows_all if is_nolr(r)}
    if ss.get("bill_lr") in nl:   # Saved Bills se bina LR wala bill khola
        ss["b_mode"] = B_MODE_NOLR; ss["b_nolr_pick"] = ss["bill_lr"]; ss["bill_lr"] = None; ss["b_for"] = None
    st.radio("Bill kaise banayein?", [B_MODE_LR, B_MODE_NOLR], key="b_mode", horizontal=True,
             help="Kuch party ko LR nahi chahiye, sirf invoice - unke liye 'Bina LR ka bill' chunein.")
    if ss.get("b_mode") == B_MODE_NOLR:
        return _nolr_bill_page(nl)
    rows = [r for r in rows_all if not is_nolr(r)]
    if not rows:
        st.info("Pehle LR save karein, phir uska bill yahan banega. Bina LR ka bill banana ho to upar '📝 Bina LR ka bill' chunein."); return
    nos = [r["lr_no"] for r in rows]
    want = ss.get("bill_lr")
    if want in nos:
        ss["b_pick"] = want; ss["bill_lr"] = None
    if ss.get("b_pick") not in nos:
        ss["b_pick"] = nos[0]
    byno = {r["lr_no"]: r for r in rows}
    st.selectbox("Kis LR ka bill?", nos, key="b_pick",
                 format_func=lambda n: f"{n} | {byno[n]['consignor']} → {byno[n]['consignee']} | Rs {lr_total(byno[n]):g}"
                                       + ("  ✅ Bill: " + str(byno[n]['bill'].get('inv_no')) if byno[n].get('bill') else "")
                                       + ("  🔗 Bill: " + str(byno[n]['billed_in'].get('inv_no')) if byno[n].get('billed_in') else ""))
    d = byno[ss["b_pick"]]
    bi = d.get("billed_in") or {}
    if bi.get("lr") in byno:
        st.info(f"LR {d['lr_no']} pehle se bill {bi.get('inv_no')} mein hai (LR {bi['lr']} ke saath).")
        st.button(f"🧾 Bill {bi.get('inv_no')} kholein", type="primary", on_click=open_bill_cb, args=(bi["lr"],))
        return
    _bill_body(d, rows, byno)

def _nolr_bill_page(nl):
    """Bina LR ka bill: party aur lines khud bharein."""
    ss = st.session_state
    opts = ["__new__"] + sorted(nl, key=lambda k: str((nl[k].get("bill") or {}).get("inv_date", "")), reverse=True)
    if ss.get("_nolr_next") in opts:   # abhi save hua bill hi chuna rahe
        ss["b_nolr_pick"] = ss.pop("_nolr_next")
    if ss.get("b_nolr_pick") not in opts:
        ss["b_nolr_pick"] = "__new__"
    if ss["b_nolr_pick"] == "__new__" and not ss.get("b_nolr_new"):
        ss["b_nolr_new"] = NOLR_PRE + dt.datetime.now().strftime("%Y%m%d%H%M%S%f")
    def _lab(k):
        if k == "__new__":
            return "➕ Naya bill (bina LR)"
        b_ = nl[k].get("bill") or {}
        return f"{b_.get('inv_no', '')} | {b_.get('buyer', '')} | {b_.get('inv_date', '')}"
    c1, c2 = st.columns([3, 1])
    c1.selectbox("Kaunsa bill?", opts, key="b_nolr_pick", format_func=_lab)
    c2.button("➕ Naya", use_container_width=True, on_click=_nolr_new_cb, key="b_nolr_newbtn")
    k = ss["b_nolr_pick"]
    if k == "__new__":
        d = {kk: "" for kk in KEYS}
        d.update({"lr_no": ss["b_nolr_new"], "no_lr": True, "items": [], "date": str(dt.date.today()), "sign": True})
    else:
        d = nl[k]
    _bill_body(d, [], {d["lr_no"]: d})

def _bill_body(d, rows, byno):
    ss = st.session_state
    nolr = is_nolr(d)
    if ss.get("b_for") != d["lr_no"] or "b_inv_no" not in ss:   # doosre page se laute to bhi bill dobara bharo
        _load_bill_state(d)
    if d.get("bill"):
        st.caption(f"Is LR ka bill {d['bill'].get('inv_no')} pehle se bana hai - badlaav karke dobara save/download kar sakte hain.")
    # kai LR ka ek bill: wahi LR jinka apna bill nahi hai aur jo kisi aur bill mein nahi judi
    def _free(r):
        if r["lr_no"] == d["lr_no"] or r.get("bill"):
            return False
        bi_ = r.get("billed_in") or {}
        return not bi_ or _norm_no(bi_.get("lr")) == _norm_no(d["lr_no"])
    free = [] if nolr else [r["lr_no"] for r in rows if _free(r)]
    ss["b_more"] = [x for x in ss.get("b_more", []) if x in free]
    st.multiselect("➕ Is bill mein aur LR jodein (ek se zyada LR ka ek bill)", free, key="b_more", on_change=_more_cb, args=(d, byno),
                   format_func=lambda n: f"{n} | {fmt_d(byno[n]['date'])} | {byno[n]['consignor']} → {byno[n]['consignee']} | Rs {lr_total(byno[n]):g}")
    lrs = [d["lr_no"]] + list(ss.get("b_more", []))
    for k in lrs:
        if f"bl_d_{k}" not in ss:
            _set_line_state(lr_line(byno[k]))

    c1, c2 = st.columns(2)
    c1.text_input("Invoice No.", key="b_inv_no")
    c2.date_input("Bill Date", key="b_inv_date", format="DD-MM-YYYY")
    used = bill_numbers(skip_lr=d["lr_no"], rows=rows)
    if _norm_no(ss["b_inv_no"]) in used:
        st.warning(f"⚠️ Invoice No {ss['b_inv_no']} pehle se LR {used[_norm_no(ss['b_inv_no'])]} ke bill mein hai! Doosra number daalein.")

    st.markdown("**Buyer (Bill to)**")
    if nolr:
        ss["b_bill_to"] = 'Doosri party'
    else:
        st.radio("Bill kiske naam?", ["Consignor", "Consignee", "Doosri party"], key="b_bill_to", format_func=lambda o: "Teesri party (naam likhein)" if o in ("Doosri party", "Third Party") else o, horizontal=True,
                 on_change=_bill_to_cb, args=(d,))
    if st.session_state.get("b_bill_to") in ("Doosri party", "Third Party") and _pn_list():
        st.selectbox("📋 Saved party chunein (ya neeche naya naam likhein)", _pn_list(), index=None, key="b_tp_pick",
                     placeholder="Naam type karke dhoondhein", on_change=_tp_pick_cb)
    st.text_input("Party ka naam", key="b_buyer", on_change=_fill_party, args=("buyer",))
    st.text_area("Address", key="b_buyer_addr", height=80, placeholder="Address (har line alag)")
    g1, g2 = st.columns(2)
    g1.text_input("GSTIN", key="b_buyer_gstin", on_change=_gst_state_cb, args=("buyer",))
    g2.selectbox("State", list(GST_STATES), key="b_buyer_state", format_func=lambda k: f"{GST_STATES[k]} ({k})")

    st.checkbox("Consignee (Ship to) bhi yahi party hai", key="b_ship_same")
    if not ss["b_ship_same"]:
        st.markdown("**Consignee (Ship to)**")
        st.text_input("Ship to - naam", key="b_shipto", on_change=_fill_party, args=("ship",))
        st.text_area("Ship to - address", key="b_ship_addr", height=80)
        s1, s2 = st.columns(2)
        s1.text_input("Ship to - GSTIN", key="b_ship_gstin", on_change=_gst_state_cb, args=("ship",))
        s2.selectbox("Ship to - State", list(GST_STATES), key="b_ship_state", format_func=lambda k: f"{GST_STATES[k]} ({k})")

    st.markdown(f"**Bill ki lines** ({len(lrs)} LR)")
    for i, k in enumerate(lrs):
        if f"bl_u_{k}" not in ss:
            ss[f"bl_u_{k}"] = "FIXED"
        l0, l2, l4, l5, l3 = st.columns([1.1, 1.2, 1.1, 1.1, 1.3])
        l0.text_input("LR No." if not nolr else "Line", value=k if not nolr else str(i + 1), disabled=True, key=f"bl_show_{k}")
        l2.text_input("Quantity", key=f"bl_q_{k}", on_change=_rate_cb, args=(k,))
        l4.text_input("Rate Rs.", key=f"bl_r_{k}", on_change=_rate_cb, args=(k,), placeholder="jaise 850",
                      help="Rate daalte hi Amount apne aap ban jaata hai (Quantity x Rate). Amount haath se bhi badal sakte hain.")
        l5.selectbox("Rate kis par", list(RATE_UNITS), key=f"bl_u_{k}", format_func=RATE_UNITS.get, on_change=_rate_cb, args=(k,))
        l3.text_input("Amount Rs.", key=f"bl_a_{k}")
        st.text_area(f"Description (LR {k})" if not nolr else "Description (kya kaam / saamaan, kahan se kahan)", key=f"bl_d_{k}", height=72)
    st.text_input("HSN/SAC", key="b_hsn")
    st.text_input("Remarks (bill par chhapega, na ho to khaali)", key="b_remarks")
    st.radio("GST", list(TAX_OPTS), key="b_tax", format_func=lambda k: TAX_OPTS[k], horizontal=True,
             help="GST: bill par RCM 5% ki tax table chhapegi (total mein nahi judta). Non GST: tax ka kuch nahi chhapega.")

    with st.expander("Dispatch details (LR se apne aap bhare hain)"):
        e1, e2 = st.columns(2)
        e1.text_input("Delivery Note", key="b_dn"); e2.date_input("Delivery Note Date", key="b_dn_date", format="DD-MM-YYYY")
        e1.text_input("Dispatch Doc No.", key="b_disp_doc"); e2.text_input("Dispatched through", key="b_through")
        e1.text_input("Destination", key="b_dest"); e2.text_input("Motor Vehicle No.", key="b_vehicle")
        e1.text_input("Reference No. & Date", key="b_ref"); e2.text_input("Other References", key="b_other")
        e1.text_input("Buyer's Order No.", key="b_order"); e2.text_input("Bill of Lading/LR-RR No.", key="b_lading")
    st.checkbox("✍️ Digital signature lagayein", key="b_sign")

    b = {k: ss["b_" + k] for k in ("inv_no", "bill_to", "buyer", "buyer_addr", "buyer_gstin", "buyer_state", "ship_same",
                                    "shipto", "ship_addr", "ship_gstin", "ship_state", "dn", "disp_doc", "through", "dest",
                                    "vehicle", "ref", "order", "other", "lading", "hsn", "tax", "sign", "remarks")}
    b["lines"] = [{"lr_no": k, "descr": re.sub(r"\s*\n\s*", " ", str(ss.get(f"bl_d_{k}", ""))).strip(), "qty": str(ss.get(f"bl_q_{k}", "")).strip(),
                   "extra": num(ss.get(f"bl_x_{k}")), "rate": str(ss.get(f"bl_r_{k}", "")).strip(), "runit": ss.get(f"bl_u_{k}", "FIXED"),
                   "amount": str(ss.get(f"bl_a_{k}", "")).strip()} for k in lrs]
    b["rate"], b["runit"] = b["lines"][0]["rate"], b["lines"][0]["runit"]
    b["lrs"] = lrs
    b["descr"] = b["lines"][0]["descr"]
    b["qty"] = b["lines"][0]["qty"] if len(lrs) == 1 else qty_total(b["lines"])
    tot_ = round(sum(num(x["amount"]) for x in b["lines"]), 2)
    b["amount"] = f"{tot_:g}" if tot_ else ""
    b["inv_no"] = str(b["inv_no"]).strip()
    b["inv_date"] = str(ss["b_inv_date"]); b["dn_date"] = str(ss["b_dn_date"])
    rate, igst, taxable, tax, grand = tax_calc(b)
    msg = f"**Taxable: Rs {inr(taxable)}**"
    if b["tax"] != "NONE":
        msg += f"  |  {'IGST' if igst else 'CGST+SGST'} {rate:g}%: Rs {inr(tax)}" + ("  (RCM - total mein nahi juda)" if b["tax"].startswith("RCM") else "")
    st.write(msg + f"  |  **Bill Total: Rs {inr(grand)}**")

    pdf = make_bill_pdf(d, b)
    k1, k2 = st.columns(2)
    k1.download_button("💾 Save + 🧾 Bill PDF", pdf, file_name=bill_pdf_name(d, b), mime="application/pdf",
                       **WIDE, type="primary", on_click=save_bill, args=(d, b, True))
    k2.button("💾 Save + 🖨️ Print", **WIDE, on_click=save_bill_print_cb, args=(d, b))
    if ss.pop("do_print_bill", False):
        st.caption("Bill save ho gaya. Print window na khule (mobile par) to ye button dabayein:")
        print_button(pdf, "🖨️ Bill Print karein", "pbill", auto=True)
    if "bmsg" in ss:
        kind, txt = ss.pop("bmsg")
        getattr(st, kind)(txt)
    with st.expander("👁️ Bill ka preview"):
        try:
            st.image(pdf_to_png(pdf), **WIDE)
        except Exception as e:
            st.caption(f"Preview nahi bana: {e}")



# ---------- PARTIES: naam, GSTIN, address ek baar - LR aur Bill dono mein apne aap ----------
def _pt_load_cb():
    ss = st.session_state
    k = ss.get("pt_pick")
    p = bill_parties().get(k) if k and k != "__new__" else None
    ss["pt_name"] = (p or {}).get("name", ""); ss["pt_gstin"] = (p or {}).get("gstin", "")
    ss["pt_addr"] = (p or {}).get("addr", ""); ss["pt_tax"] = tax_mode((p or {}).get("tax"))

def _pt_save_cb():
    ss = st.session_state
    nm = str(ss.get("pt_name", "")).strip()
    g = re.sub(r"\s+", "", str(ss.get("pt_gstin", ""))).upper()
    if not nm:
        ss["ptmsg"] = ("error", "Party ka naam zaroori hai."); return
    if g and not GSTIN_RE.match(g):
        ss["ptmsg"] = ("error", f"GSTIN {g} sahi nahi lag raha (15 akshar, jaise 08AAACI9363D1ZK)."); return
    old = ss.get("pt_pick")
    try:
        p = bill_parties(); key = _mkey(nm, g)
        if key != old and key in p:
            ss["ptmsg"] = ("error", f"'{nm}' isi GSTIN ke saath pehle se list mein hai. Upar se use chunkar badlein."); return
        prev = p.pop(old, {}) if old and old != "__new__" else {}
        code = state_of(g)[0]
        p[key] = {"name": nm, "addr": str(ss.get("pt_addr", "")).strip(), "gstin": g, "tax": ss.get("pt_tax", "NONE"),
                  "state": code if code in GST_STATES else prev.get("state", "")}
        _party_write(p)
        ss["ptmsg"] = ("success", f"Party '{nm}' save ho gayi. Ab LR aur Bill mein iska GSTIN/address apne aap aayega.")
        ss["pt_pick"] = key
    except Exception as e:
        ss["ptmsg"] = ("error", f"Save nahi hua: {e}")


def parties_page():
    import pandas as pd
    ss = st.session_state
    st.subheader("🏢 Parties (Consignor / Consignee / Bill wali party)")
    st.caption("Party ka naam, GSTIN aur address yahan ek baar daalein. LR form mein naam likhte hi GSTIN, aur Bill mein address + GSTIN apne aap aa jaayega. "
               "LR ya Bill save karne par bhi party yahan apne aap jud jaati hai. "
               "Ek hi company ki alag state ki branch (alag GSTIN) alag line mein rehti hai.")
    try:
        parties = bill_parties()
    except Exception as e:
        st.error(f"Parties nahi mil payi: {e}"); return
    keys = sorted(parties, key=lambda k: parties[k].get("name", k))
    q = st.text_input("🔍 Party dhoondhein", key="pt_q").strip().lower()
    shown = [k for k in keys if not q or q in (parties[k].get("name", "") + " " + parties[k].get("gstin", "")).lower()]
    if shown:
        pick_table(pd.DataFrame([{"Party": parties[k].get("name", k), "GSTIN": parties[k].get("gstin", ""),
                                    "State": GST_STATES.get(parties[k].get("state", ""), ""),
                                    "Address": str(parties[k].get("addr", "")).replace("\n", ", "),
                                    "Bill GST": TAX_OPTS.get(tax_mode(parties[k].get("tax")), "")} for k in shown]), [A_party(k) for k in shown], "tb1")
        st.caption(CLICK)
    st.write(f"**{len(keys)} party**")
    opts = ["__new__"] + keys
    if ss.get("pt_pick") not in opts:
        ss["pt_pick"] = "__new__"; _pt_load_cb()
    for k_ in ("pt_name", "pt_gstin", "pt_addr"):
        ss.setdefault(k_, "")
    ss.setdefault("pt_tax", "NONE")
    st.selectbox("Nayi party jodein ya purani badlein", opts, key="pt_pick", on_change=_pt_load_cb,
                 format_func=lambda k: "➕ Nayi party" if k == "__new__" else f"✏️ {parties[k].get('name', k)}" + (f" ({parties[k]['gstin']})" if parties[k].get("gstin") else ""))
    with st.form("pt_form"):
        a, b = st.columns(2)
        a.text_input("Party ka naam", key="pt_name")
        b.text_input("GSTIN", key="pt_gstin", placeholder="na ho to khaali")
        st.text_area("Address (bill par chhapega)", key="pt_addr", height=80)
        st.radio("Bill mein GST", list(TAX_OPTS), key="pt_tax", format_func=lambda k: TAX_OPTS[k], horizontal=True)
        st.form_submit_button("💾 Party save karein", type="primary", **WIDE, on_click=_pt_save_cb)
    if ss.get("pt_pick") not in (None, "__new__"):
        delete_ui("party", ss["pt_pick"], f"Party {parties[ss['pt_pick']].get('name', '')}")
    if "ptmsg" in ss:
        kind, txt = ss.pop("ptmsg"); getattr(st, kind)(txt)

# ---------- LR REGISTER (form se entry + software ki LR -> professional Excel) ----------
REG_KEY = "__LR_REGISTER__"

def reg_manual():
    try:
        return json.loads(kv_get(REG_KEY) or "[]")
    except Exception:
        return []

def reg_manual_save(rows):
    kv_set(REG_KEY, json.dumps(rows, ensure_ascii=False))

def reg_rows(include_saved=True):
    """Register ki saari lines: haath se jodi hui + software mein bani LR (ek LR do baar nahi)."""
    out, seen = [], set()
    if include_saved:
        try:
            for x in lr_all():
                out.append({"date": str(x.get("date", "")), "lr_no": x["lr_no"], "consignor": x.get("consignor", ""),
                            "consignee": x.get("consignee", ""), "frm": x.get("frm", ""), "to": x.get("to", ""),
                            "truck": x.get("truck", ""), "src": "Software"})
                seen.add(_norm_no(x["lr_no"]))
        except Exception:
            pass
    for i, m in enumerate(reg_manual()):
        if _norm_no(m.get("lr_no")) in seen:
            continue
        out.append(dict(m, src="Form", idx=i)); seen.add(_norm_no(m.get("lr_no")))
    def k(r):
        try:
            return (dt.date.fromisoformat(r["date"]), r["lr_no"])
        except ValueError:
            return (dt.date.max, r["lr_no"])
    return sorted(out, key=k)

def _xl_wrap_row(ws, r, cols_widths, base=18):
    """Lambe naam (jaise ek se zyada Consignor) agli line mein aa jaayein: wrap + row ki oonchai badhao."""
    import textwrap
    from openpyxl.styles import Alignment
    lines = 1
    for col, w in cols_widths:
        c = ws.cell(r, col)
        txt = str(c.value or "")
        if not txt:
            continue
        c.alignment = Alignment(horizontal=c.alignment.horizontal, vertical="center", wrap_text=True, indent=c.alignment.indent)
        cpl = max(4, int(w * 1.05) - 2)   # Arial 10 mein lagbhag itne akshar ek line mein
        n = sum(max(1, len(textwrap.wrap(part, cpl))) for part in txt.split("\n"))
        lines = max(lines, n)
    ws.row_dimensions[r].height = max(base, 13.5 * lines + 4)

def reg_xlsx(rows, period=""):
    """LR Register ki professional Excel (company naam, address, GSTIN ke saath)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    from openpyxl.worksheet.datavalidation import DataValidation
    ORANGE, BLUE, BAND = "0C1E44", "35528A", "F7F9FC"
    thin = Side(style="thin", color="9E9E9E"); box = Border(left=thin, right=thin, top=thin, bottom=thin)
    F = lambda **k: Font(name="Arial", **k)
    wb = Workbook(); ws = wb.active; ws.title = "LR Register"
    HEADS = ["SN", "Date", "LR Number", "Name of Consignor", "Name of Consignee", "From", "To", "Truck Number"]
    KEYS_ = [None, "date", "lr_no", "consignor", "consignee", "frm", "to", "truck"]
    COLS = "ABCDEFGH"; LC = COLS[len(HEADS) - 1]; CENTER = (1, 2, 3, 8)
    for col, w in zip(COLS, (6, 12, 12, 32, 32, 16, 16, 15)):
        ws.column_dimensions[col].width = w
    def band(row, text, size, color, bold=True, fill=None, h=None):
        ws.merge_cells(f"A{row}:{LC}{row}"); c = ws[f"A{row}"]; c.value = text
        c.font = F(size=size, bold=bold, color=color); c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        if fill:
            for col in COLS:
                ws[f"{col}{row}"].fill = PatternFill("solid", fgColor=fill)
        if h:
            ws.row_dimensions[row].height = h
    band(1, cfg("COMPANY_NAME", "Transport Company").upper(), 18, ORANGE, h=30)
    band(2, cfg("COMPANY_ADDRESS").replace("\n", ", "), 10, "333333", bold=False, h=16)
    info = [x for x in (f"GSTIN: {cfg('GSTIN')}" if cfg("GSTIN") else "", f"Mob: {cfg('MOBILES')}" if cfg("MOBILES") else "", cfg("EMAIL")) if x]
    band(3, "     |     ".join(info), 9.5, "333333", bold=False, h=16)
    band(4, "LR REGISTER" + (f"   ({period})" if period else ""), 13, "FFFFFF", fill=BLUE, h=24)
    ws.row_dimensions[5].height = 6
    HDR, FIRST = 6, 7
    for i, h in enumerate(HEADS):
        c = ws.cell(HDR, i + 1, h)
        c.font = F(size=10.5, bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor=ORANGE)
        c.alignment = Alignment(horizontal="center", vertical="center"); c.border = box
    ws.row_dimensions[HDR].height = 22
    extra = 50   # aage haath se likhne ke liye khaali lines
    LAST = FIRST + len(rows) + extra - 1
    for n in range(len(rows) + extra):
        r = FIRST + n
        if n < len(rows):
            x = rows[n]
            ws.cell(r, 1, n + 1)
            try:
                ws.cell(r, 2, dt.date.fromisoformat(str(x.get("date"))))
            except ValueError:
                ws.cell(r, 2, str(x.get("date") or ""))
            for col in range(3, len(HEADS) + 1):
                ws.cell(r, col, str(x.get(KEYS_[col - 1]) or ""))
        else:
            ws.cell(r, 1, f'=IF(C{r}="","",MAX($A${FIRST}:A{r - 1})+1)')
        for col in range(1, len(HEADS) + 1):
            c = ws.cell(r, col); c.border = box; c.font = F(size=10)
            c.alignment = Alignment(horizontal="center" if col in CENTER else "left", vertical="center", indent=0 if col in CENTER else 1)
            if n % 2:
                c.fill = PatternFill("solid", fgColor=BAND)
            if col >= 3:
                c.number_format = "@"
        ws.cell(r, 2).number_format = "dd-mm-yyyy"
        ws.row_dimensions[r].height = 18
        if n < len(rows):
            _xl_wrap_row(ws, r, [(4, 32), (5, 32), (6, 16), (7, 16), (8, 15)])
    dv = DataValidation(type="date", operator="greaterThan", formula1="DATE(2000,1,1)", allow_blank=True, showErrorMessage=True,
                        errorTitle="Date galat hai", error="Date dd-mm-yyyy mein likhein, jaise 10-12-2026")
    ws.add_data_validation(dv); dv.add(f"B{FIRST}:B{LAST}")
    ws.freeze_panes = f"A{FIRST}"; ws.auto_filter.ref = f"A{HDR}:{LC}{LAST}"
    ws.print_title_rows = f"{HDR}:{HDR}"; ws.print_area = f"A1:{LC}{LAST}"
    ws.page_setup.orientation = "landscape"; ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0; ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_options.horizontalCentered = True
    ws.page_margins.left = ws.page_margins.right = 0.4; ws.page_margins.top = 0.5; ws.page_margins.bottom = 0.6
    ws.oddFooter.center.text = "Page &P of &N"; ws.oddFooter.right.text = cfg("COMPANY_NAME"); ws.oddFooter.right.size = 8
    ws.sheet_view.showGridLines = False
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()

def _reg_add_cb():
    ss = st.session_state
    no = str(ss.get("rg_lr", "")).strip()
    if not no:
        ss["rgmsg"] = ("error", "LR Number zaroori hai."); return
    if not (str(ss.get("rg_cnor", "")).strip() or str(ss.get("rg_cnee", "")).strip()):
        ss["rgmsg"] = ("error", "Consignor ya Consignee ka naam daalein."); return
    if any(_norm_no(r["lr_no"]) == _norm_no(no) and (ss.get("rg_edit") is None or r.get("idx") != ss["rg_edit"]) for r in reg_rows(True)):
        ss["rgmsg"] = ("error", f"LR {no} pehle se register mein hai. Dobara nahi joda."); return
    rows = reg_manual()
    _reg_put(rows, {"date": str(ss["rg_date"]), "lr_no": no, "consignor": str(ss.get("rg_cnor", "")).strip(),
                 "consignee": str(ss.get("rg_cnee", "")).strip(), "frm": str(ss.get("rg_frm", "")).strip(),
                 "to": str(ss.get("rg_place_to", "")).strip(), "truck": str(ss.get("rg_truck", "")).strip().upper()})
    try:
        reg_manual_save(rows)
        ss["rgmsg"] = ("success", f"LR {no} " + ("badal di gayi." if ss.get("rg_edit") is not None else "register mein jud gayi."))
        ss["rg_edit"] = None
        for k in ("rg_lr", "rg_cnor", "rg_cnee", "rg_frm", "rg_place_to", "rg_truck"):
            ss[k] = ""
    except Exception as e:
        ss["rgmsg"] = ("error", f"Save nahi hua: {e}")


def register_page():
    ss = st.session_state
    st.subheader("📒 LR Register")
    st.caption("Software mein bani LR apne aap register mein aati hain. Bahar (haath se) bani LR neeche form se jodein.")
    ss.setdefault("rg_date", dt.date.today())
    with st.form("rg_form"):
        a, b = st.columns(2)
        a.date_input("Date", key="rg_date", format="DD-MM-YYYY")
        b.text_input("LR Number", key="rg_lr")
        a.text_input("Name of Consignor", key="rg_cnor")
        b.text_input("Name of Consignee", key="rg_cnee")
        a.text_input("From", key="rg_frm")
        b.text_input("To", key="rg_place_to")
        a.text_input("Truck Number", key="rg_truck")
        st.form_submit_button("💾 Badlav save karein" if ss.get("rg_edit") is not None else "➕ Register mein jodein", type="primary", **WIDE, on_click=_reg_add_cb)
    if "rgmsg" in ss:
        kind, txt = ss.pop("rgmsg"); getattr(st, kind)(txt)

    rows_all = reg_rows(st.checkbox("Software mein bani LR bhi register mein dikhayein", value=True, key="rg_inc"))
    dates = []
    for r in rows_all:
        try:
            dates.append(dt.date.fromisoformat(r["date"]))
        except ValueError:
            pass
    f1, f2 = st.columns(2)
    d_from = f1.date_input("Kab se", value=min(dates) if dates else dt.date.today(), format="DD-MM-YYYY", key="rg_from")
    d_to = f2.date_input("Kab tak", value=max(dates + [dt.date.today()]), format="DD-MM-YYYY", key="rg_to")
    def inrange(r):
        try:
            return d_from <= dt.date.fromisoformat(r["date"]) <= d_to
        except ValueError:
            return True
    rows = [r for r in rows_all if inrange(r)]
    st.write(f"**{len(rows)} LR**  ({d_from.strftime('%d-%m-%Y')} se {d_to.strftime('%d-%m-%Y')})")
    if rows:
        import pandas as pd
        pick_table(pd.DataFrame([{"SN": i + 1, "Date": fmt_d(r["date"]), "LR Number": r["lr_no"], "Name of Consignor": r["consignor"],
                                    "Name of Consignee": r["consignee"], "From": r.get("frm", ""), "To": r.get("to", ""),
                                    "Truck Number": r["truck"], "Kahan se": r["src"]}
                                   for i, r in enumerate(rows)]), A_regs(rows), "tb2")
        st.caption(CLICK)
    period = f"{d_from.strftime('%d-%m-%Y')} to {d_to.strftime('%d-%m-%Y')}" if rows else ""
    st.download_button("📥 Excel Register download karein", reg_xlsx(rows, period),
                       file_name=f"LR_Register_{d_from.strftime('%d-%m-%Y')}_to_{d_to.strftime('%d-%m-%Y')}.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                       type="primary", **WIDE)
    rk_reg_pdf(rows, period)

def saved_bills_page():
    ss = st.session_state
    st.subheader("🗂️ Saved Bills")
    try:
        rows = [r for r in lr_all(True) if (r.get("bill") or {}).get("inv_no")]
    except Exception as e:
        st.error(f"Bills nahi mil paye: {e}"); return
    if not rows:
        st.info("Abhi koi bill save nahi hua. LR ka bill '🧾 Bill' section se banayein."); return
    def bdate(r):
        try:
            return dt.date.fromisoformat(str(r["bill"].get("inv_date")))
        except ValueError:
            return None
    q = st.text_input("🔍 Dhoondhein (Invoice No / Party / GSTIN / LR No / Truck)", key="sb_q").strip().lower()
    ds = [x for x in (bdate(r) for r in rows) if x]
    f1, f2 = st.columns(2)
    d_from = f1.date_input("Kab se", value=min(ds) if ds else dt.date.today(), format="DD-MM-YYYY", key="sb_from")
    d_to = f2.date_input("Kab tak", value=max(ds + [dt.date.today()]), format="DD-MM-YYYY", key="sb_to")
    def keep(r):
        b = r["bill"]; dd = bdate(r)
        if dd and not (d_from <= dd <= d_to):
            return False
        hay = " ".join(str(x) for x in (b.get("inv_no"), b.get("buyer"), b.get("buyer_gstin"), r["lr_no"], " ".join(b.get("lrs") or []), b.get("vehicle"), r.get("truck"))).lower()
        return q in hay if q else True
    shown = sorted([r for r in rows if keep(r)], key=lambda r: (bdate(r) or dt.date.min, str(r["bill"].get("inv_no"))), reverse=True)
    tot_t = tot_g = 0.0
    table = []
    for r in shown:
        b = r["bill"]; rate, igst, taxable, tax, grand = tax_calc(b)
        tot_t += taxable; tot_g += grand
        table.append({"Invoice No": b.get("inv_no"), "Date": fmt_d(b.get("inv_date")), "LR No": "Bina LR" if is_nolr(r) else ", ".join(b.get("lrs") or [r["lr_no"]]),
                      "Party (Bill to)": b.get("buyer"), "GSTIN": b.get("buyer_gstin", ""),
                      "GST": TAX_OPTS.get(tax_mode(b.get("tax")), ""), "Amount": inr(taxable),
                      "Tax (RCM)": inr(tax) if tax else "", "Bill Total": inr(grand)})
    st.write(f"**{len(shown)} bill**  |  Amount: Rs {inr(tot_t)}  |  Bill Total: Rs {inr(tot_g)}")
    if not shown:
        st.info("In filters mein koi bill nahi mila."); return
    import pandas as pd
    pick_table(pd.DataFrame(table), [A_bill(r) for r in shown], "tb3")
    st.caption(CLICK)
    idx = st.selectbox("Bill chunein", range(len(shown)), key="sb_pick",
                       format_func=lambda i: f"{shown[i]['bill'].get('inv_no')} | {shown[i]['bill'].get('buyer')} | LR {shown[i]['lr_no']} | Rs {table[i]['Bill Total']}")
    r = shown[idx]; b = r["bill"]
    try:
        pdf = make_bill_pdf(r, b)
    except Exception as e:
        st.error(f"Bill PDF nahi bani: {e}"); return
    c1, c2 = st.columns(2)
    c1.button("✏️ Bill kholein / badlein", type="primary", **WIDE, on_click=open_bill_cb, args=(r["lr_no"],))
    c2.download_button("📄 Bill PDF download", pdf, file_name=bill_pdf_name(r, b), mime="application/pdf", **WIDE)
    delete_ui("bill", r["lr_no"], f"Bill {b.get('inv_no', '')}", "Sirf bill hatega, LR saved rahenge.")
    p1, p2 = st.columns(2)
    with p1:
        print_button(pdf, f"🖨️ Bill {b.get('inv_no', '')} Print", "sbp")
    with p2:
        try:
            print_button(make_pdf(r), f"🖨️ LR {r['lr_no']} Print", "sbl")
        except Exception:
            pass
    with st.expander("👁️ Bill ka preview"):
        try:
            st.image(pdf_to_png(pdf), **WIDE)
        except Exception as e:
            st.caption(f"Preview nahi bana: {e}")

# ---------- REPORTS: din-wise / mahine-wise LR report (screen + Excel) ----------
def _lr_date(r):
    try:
        return dt.date.fromisoformat(str(r.get("date")))
    except ValueError:
        return None

def report_data(d_from, d_to):
    rows = []
    for r in lr_all():
        dd = _lr_date(r)
        if dd and d_from <= dd <= d_to:
            rows.append(r)
    return sorted(rows, key=lambda r: (_lr_date(r), str(r["lr_no"])))

def _months(d_from, d_to):
    out, y, m = [], d_from.year, d_from.month
    while (y, m) <= (d_to.year, d_to.month):
        out.append(dt.date(y, m, 1)); m += 1
        if m == 13:
            y, m = y + 1, 1
    return out

def report_xlsx(rows, d_from, d_to):
    """3 sheet: Day-wise, Month-wise (dono formulas se LR Details par), aur LR Details."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    ORANGE, BLUE, BAND, TOT = "0C1E44", "35528A", "F7F9FC", "DCE6F5"
    thin = Side(style="thin", color="9E9E9E"); box = Border(left=thin, right=thin, top=thin, bottom=thin)
    F = lambda **k: Font(name="Arial", **k)
    MONEY = '#,##0.00;-#,##0.00;"-"'; CNT = '0;-0;"-"'
    period = f"{d_from.strftime('%d-%m-%Y')} to {d_to.strftime('%d-%m-%Y')}"
    wb = Workbook()

    def header(ws, title, ncol, widths):
        cols = [chr(65 + i) for i in range(ncol)]; lc = cols[-1]
        for col, w in zip(cols, widths):
            ws.column_dimensions[col].width = w
        def band(row, text, size, color, bold=True, fill=None, h=None):
            ws.merge_cells(f"A{row}:{lc}{row}"); c = ws[f"A{row}"]; c.value = text
            c.font = F(size=size, bold=bold, color=color); c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            if fill:
                for col in cols:
                    ws[f"{col}{row}"].fill = PatternFill("solid", fgColor=fill)
            if h:
                ws.row_dimensions[row].height = h
        band(1, cfg("COMPANY_NAME", "Transport Company").upper(), 16, ORANGE, h=26)
        band(2, cfg("COMPANY_ADDRESS").replace("\n", ", "), 9.5, "333333", bold=False, h=15)
        info = [x for x in (f"GSTIN: {cfg('GSTIN')}" if cfg("GSTIN") else "", f"Mob: {cfg('MOBILES')}" if cfg("MOBILES") else "") if x]
        band(3, "     |     ".join(info), 9, "333333", bold=False, h=15)
        band(4, f"{title}   ({period})", 12.5, "FFFFFF", fill=BLUE, h=22)
        ws.row_dimensions[5].height = 6
        ws.sheet_view.showGridLines = False
        ws.page_setup.paperSize = ws.PAPERSIZE_A4; ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True; ws.print_options.horizontalCentered = True
        ws.page_margins.left = ws.page_margins.right = 0.4
        ws.oddFooter.center.text = "Page &P of &N"; ws.oddFooter.right.text = cfg("COMPANY_NAME"); ws.oddFooter.right.size = 8
        return cols

    def head_row(ws, heads, r=6):
        for i, h in enumerate(heads):
            c = ws.cell(r, i + 1, h); c.font = F(size=10, bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor=ORANGE); c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True); c.border = box
        ws.row_dimensions[r].height = 30

    def style_row(ws, r, n, ncol, center=(), fmt=None, total=False):
        for col in range(1, ncol + 1):
            c = ws.cell(r, col); c.border = box; c.font = F(size=10, bold=total)
            c.alignment = Alignment(horizontal="center" if col in center else ("right" if fmt and col in fmt else "left"), vertical="center", indent=0 if (col in center or (fmt and col in fmt)) else 1)
            if total:
                c.fill = PatternFill("solid", fgColor=TOT)
            elif n % 2:
                c.fill = PatternFill("solid", fgColor=BAND)
            if fmt and col in fmt:
                c.number_format = fmt[col]

    # ---- LR Details (pehle bana lete hain, baaki sheet isse formulas lete hain) ----
    det = wb.active; det.title = "LR Details"
    wd = header(det, "LR DETAILS", 13, (6, 11, 11, 26, 26, 13, 13, 13, 11, 10, 13, 13, 13))
    head_row(det, ["SN", "Date", "LR Number", "Consignor", "Consignee", "From", "To", "Truck No.", "Weight", "Freight Type",
                   "Freight (Rs)", "Advance (Rs)", "Balance (Rs)"])
    FIRST = 7
    for n, r in enumerate(rows):
        i = FIRST + n
        vals = [n + 1, _lr_date(r), str(r["lr_no"]), r.get("consignor", ""), r.get("consignee", ""), r.get("frm", ""), r.get("to", ""),
                r.get("truck", ""), wtxt(r), r.get("ftype", ""), lr_total(r), num(r.get("advance"))]
        for col, v in enumerate(vals, 1):
            det.cell(i, col, v)
        det.cell(i, 13, f"=K{i}-L{i}")
        style_row(det, i, n, 13, center=(1, 2, 3, 8, 10), fmt={11: MONEY, 12: MONEY, 13: MONEY})
        det.cell(i, 2).number_format = "dd-mm-yyyy"
        _xl_wrap_row(det, i, [(4, 26), (5, 26), (6, 13), (7, 13), (8, 13), (9, 11)])
    last = FIRST + max(len(rows), 1) - 1
    tr = last + 1
    det.cell(tr, 1, "Total"); det.merge_cells(f"A{tr}:J{tr}")
    for col, L in ((11, "K"), (12, "L"), (13, "M")):
        det.cell(tr, col, f"=SUM({L}{FIRST}:{L}{last})")
    style_row(det, tr, 0, 13, center=(1,), fmt={11: MONEY, 12: MONEY, 13: MONEY}, total=True)
    det.freeze_panes = f"A{FIRST}"; det.auto_filter.ref = f"A6:M{last}"; det.print_title_rows = "6:6"
    det.page_setup.orientation = "landscape"
    RNG = lambda col: f"'LR Details'!${col}${FIRST}:${col}${last}"

    # ---- Day-wise ----
    dw = wb.create_sheet("Day-wise", 0)
    header(dw, "DAY-WISE LR REPORT", 7, (6, 13, 12, 10, 16, 16, 16))
    head_row(dw, ["SN", "Date", "Day", "No. of LR", "Freight (Rs)", "Advance (Rs)", "Balance (Rs)"])
    days = [d_from + dt.timedelta(days=k) for k in range((d_to - d_from).days + 1)]
    for n, day in enumerate(days):
        i = FIRST + n
        dw.cell(i, 1, n + 1); dw.cell(i, 2, day); dw.cell(i, 3, day.strftime("%A"))
        dw.cell(i, 4, f"=COUNTIFS({RNG('B')},B{i})")
        dw.cell(i, 5, f"=SUMIFS({RNG('K')},{RNG('B')},B{i})")
        dw.cell(i, 6, f"=SUMIFS({RNG('L')},{RNG('B')},B{i})")
        dw.cell(i, 7, f"=E{i}-F{i}")
        style_row(dw, i, n, 7, center=(1, 2, 3, 4), fmt={4: CNT, 5: MONEY, 6: MONEY, 7: MONEY})
        dw.cell(i, 2).number_format = "dd-mm-yyyy"
    dl = FIRST + len(days) - 1; t = dl + 1
    dw.cell(t, 1, "Total"); dw.merge_cells(f"A{t}:C{t}")
    for col, L in ((4, "D"), (5, "E"), (6, "F"), (7, "G")):
        dw.cell(t, col, f"=SUM({L}{FIRST}:{L}{dl})")
    style_row(dw, t, 0, 7, center=(1, 4), fmt={4: CNT, 5: MONEY, 6: MONEY, 7: MONEY}, total=True)
    dw.freeze_panes = f"A{FIRST}"; dw.print_title_rows = "6:6"; dw.page_setup.orientation = "portrait"

    # ---- Month-wise ----
    mw = wb.create_sheet("Month-wise", 1)
    header(mw, "MONTH-WISE LR REPORT", 6, (6, 16, 10, 17, 17, 17))
    head_row(mw, ["SN", "Month", "No. of LR", "Freight (Rs)", "Advance (Rs)", "Balance (Rs)"])
    months = _months(d_from, d_to)
    for n, m1 in enumerate(months):
        i = FIRST + n
        nxt = dt.date(m1.year + (m1.month == 12), m1.month % 12 + 1, 1)
        lo, hi = max(m1, d_from), min(nxt - dt.timedelta(days=1), d_to)
        mw.cell(i, 1, n + 1); mw.cell(i, 2, m1.strftime("%B %Y"))
        cond = f'{RNG("B")},">="&DATE({lo.year},{lo.month},{lo.day}),{RNG("B")},"<="&DATE({hi.year},{hi.month},{hi.day})'
        mw.cell(i, 3, f"=COUNTIFS({cond})")
        mw.cell(i, 4, f"=SUMIFS({RNG('K')},{cond})")
        mw.cell(i, 5, f"=SUMIFS({RNG('L')},{cond})")
        mw.cell(i, 6, f"=D{i}-E{i}")
        style_row(mw, i, n, 6, center=(1, 2, 3), fmt={3: CNT, 4: MONEY, 5: MONEY, 6: MONEY})
    ml = FIRST + len(months) - 1; t = ml + 1
    mw.cell(t, 1, "Total"); mw.merge_cells(f"A{t}:B{t}")
    for col, L in ((3, "C"), (4, "D"), (5, "E"), (6, "F")):
        mw.cell(t, col, f"=SUM({L}{FIRST}:{L}{ml})")
    style_row(mw, t, 0, 6, center=(1, 3), fmt={3: CNT, 4: MONEY, 5: MONEY, 6: MONEY}, total=True)
    mw.freeze_panes = f"A{FIRST}"; mw.page_setup.orientation = "portrait"
    wb.active = 0
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()

def reports_page():
    import pandas as pd
    st.subheader("📊 LR Reports")
    today = dt.date.today()
    fy0 = today.year if today.month >= 4 else today.year - 1
    mode = st.radio("Kis samay ki report?", ["Is mahina", "Mahina chunein", "Financial year", "Apni dates"], horizontal=True, key="rp_mode")
    if mode == "Is mahina":
        d_from, d_to = today.replace(day=1), today
    elif mode == "Mahina chunein":
        opts = []
        y, m = today.year, today.month
        for _ in range(24):
            opts.append(dt.date(y, m, 1)); m -= 1
            if m == 0:
                y, m = y - 1, 12
        m1 = st.selectbox("Mahina", opts, format_func=lambda x: x.strftime("%B %Y"), key="rp_month")
        nxt = dt.date(m1.year + (m1.month == 12), m1.month % 12 + 1, 1)
        d_from, d_to = m1, min(nxt - dt.timedelta(days=1), today) if m1 <= today else nxt - dt.timedelta(days=1)
    elif mode == "Financial year":
        fy = st.selectbox("Financial year", [fy0 - k for k in range(5)], format_func=lambda y: f"{y}-{str(y + 1)[2:]} (Apr {y} - Mar {y + 1})", key="rp_fy")
        d_from, d_to = dt.date(fy, 4, 1), min(dt.date(fy + 1, 3, 31), today)
    else:
        c1, c2 = st.columns(2)
        d_from = c1.date_input("Kab se", value=today.replace(day=1), format="DD-MM-YYYY", key="rp_from")
        d_to = c2.date_input("Kab tak", value=today, format="DD-MM-YYYY", key="rp_to")
        if d_to < d_from:
            st.error("'Kab tak' ki date 'Kab se' ke baad honi chahiye."); return
    try:
        rows = report_data(d_from, d_to)
    except Exception as e:
        st.error(f"LR nahi mil paye: {e}"); return
    fr = sum(lr_total(r) for r in rows); adv = sum(num(r.get("advance")) for r in rows)
    st.caption(f"{d_from.strftime('%d-%m-%Y')} se {d_to.strftime('%d-%m-%Y')}")
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Kul LR", len(rows)); k2.metric("Freight", "₹ " + inr(fr).removesuffix(".00")); k3.metric("Advance", "₹ " + inr(adv).removesuffix(".00")); k4.metric("Balance", "₹ " + inr(fr - adv).removesuffix(".00"))
    if not rows:
        st.info("Is samay mein koi LR nahi bani.")
    t1, t2, t3 = st.tabs(["📅 Day-wise", "🗓️ Month-wise", "📄 LR list"])
    with t1:
        by = {}
        for r in rows:
            g = by.setdefault(_lr_date(r), [0, 0.0, 0.0]); g[0] += 1; g[1] += lr_total(r); g[2] += num(r.get("advance"))
        st.dataframe(pd.DataFrame([{"Date": dd.strftime("%d-%m-%Y"), "Day": dd.strftime("%A"), "No. of LR": v[0],
                                    "Freight": inr(v[1]), "Advance": inr(v[2]), "Balance": inr(v[1] - v[2])}
                                   for dd, v in sorted(by.items())]), hide_index=True, **WIDE)
        st.caption("Screen par sirf LR wale din. Excel mein poore samay ka har din aata hai.")
    with t2:
        bm = {}
        for r in rows:
            k = _lr_date(r).replace(day=1); g = bm.setdefault(k, [0, 0.0, 0.0]); g[0] += 1; g[1] += lr_total(r); g[2] += num(r.get("advance"))
        st.dataframe(pd.DataFrame([{"Month": k.strftime("%B %Y"), "No. of LR": v[0], "Freight": inr(v[1]), "Advance": inr(v[2]),
                                    "Balance": inr(v[1] - v[2])} for k, v in sorted(bm.items())]), hide_index=True, **WIDE)
    with t3:
        pick_table(pd.DataFrame([{"Date": _lr_date(r).strftime("%d-%m-%Y"), "LR No": r["lr_no"], "Consignor": r.get("consignor", ""),
                                    "Consignee": r.get("consignee", ""), "From": r.get("frm", ""), "To": r.get("to", ""),
                                    "Truck": r.get("truck", ""), "Freight": inr(lr_total(r))} for r in rows]), [A_lr(r) for r in rows], "tb4")
        st.caption(CLICK)
    st.download_button("📥 Excel Report download karein (Day-wise + Month-wise + LR Details)", report_xlsx(rows, d_from, d_to),
                       file_name=f"LR_Report_{d_from.strftime('%d-%m-%Y')}_to_{d_to.strftime('%d-%m-%Y')}.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", type="primary", **WIDE)
    rk_lr_pdf(rows, d_from, d_to)

# ---------- TRUCK REPORT: truck number se - us truck mein kaun-kaun si LR ka maal hai ----------
def _wt_kg(text):
    """'23 MT' / '500 KG' -> kg. Fixed ya unit samajh na aaye to None."""
    t, u = parse_wt(text)
    m = re.search(r"\d+(?:\.\d+)?", t)
    if not m or not re.search(r"\b(MT|KG)\b", t):
        return None
    return float(m.group(0)) * (1000 if re.search(r"\bMT\b", t) else 1)

def truck_rows(truck=None):
    """Is truck ki saari LR (register mein haath se jodi LR bhi), purani se nayi."""
    out, seen = [], set()
    for r in lr_all():
        seen.add(_norm_no(r["lr_no"]))
        if truck_key(r.get("truck")) and (truck is None or truck_key(r.get("truck")) == truck):
            out.append(r)
    for m in reg_manual():
        if _norm_no(m.get("lr_no")) not in seen and truck_key(m.get("truck")) and (truck is None or truck_key(m.get("truck")) == truck):
            out.append(dict(m, items=[], _manual=True))
    return sorted(out, key=lambda r: (_lr_date(r) or dt.date.min, str(r["lr_no"])))

def truck_line(r):
    its = r.get("items") or []
    goods = "; ".join(" ".join(x for x in (i.get("packages"), i.get("packing"), i.get("descr")) if x) for i in its)
    tot, adv = lr_total(r), num(r.get("advance"))
    return {"date": _lr_date(r), "lr_no": str(r["lr_no"]), "frm": r.get("frm", ""), "to": r.get("to", ""), "consignor": r.get("consignor", ""),
            "consignee": r.get("consignee", ""), "goods": goods or ("(register entry)" if r.get("_manual") else ""),
            "pk": sum(num(i.get("packages")) for i in its), "wt": wtxt(r), "kg": _wt_kg(wtxt(r)), "tot": tot, "adv": adv, "bal": tot - adv}

def truck_totals(ls):
    kg = sum(x["kg"] for x in ls if x["kg"] is not None)
    return {"n": len(ls), "pk": sum(x["pk"] for x in ls), "kg": kg, "nokg": sum(1 for x in ls if x["kg"] is None),
            "tot": sum(x["tot"] for x in ls), "adv": sum(x["adv"] for x in ls), "bal": sum(x["bal"] for x in ls)}

TR_COLS = [("SN", 24, "c"), ("Date", 50, "c"), ("G.R. No.", 72, "l"), ("From", 72, "l"), ("To", 72, "l"), ("Consignor", 100, "l"), ("Consignee", 100, "l"),
           ("Material (maal)", 130, "l"), ("Pkgs", 36, "r"), ("Weight", 58, "r"), ("Freight", 58, "r"), ("Advance", 54, "r"), ("Balance", 58, "r")]

def truck_pdf(truck, ls, period, money=True):
    """Truck loading report - A4 landscape, jitni LR utne page."""
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib import colors
    from xml.sax.saxutils import escape
    NAVY = colors.Color(0.05, 0.12, 0.27)
    W, H = 842.0, 595.0
    cols = TR_COLS if money else TR_COLS[:10]
    ws = [w for _h, w, _a in cols]; k = (W - 48) / sum(ws); ws = [w * k for w in ws]
    ps = {a: ParagraphStyle("p" + a, fontName="Helvetica", fontSize=7.6, leading=9.2, alignment={"l": 0, "c": 1, "r": 2}[a], wordWrap="CJK" if False else None) for a in "lcr"}
    hs = {a: ParagraphStyle("h" + a, parent=ps[a], fontName="Helvetica-Bold", textColor=colors.white) for a in "lcr"}
    bs = {a: ParagraphStyle("b" + a, parent=ps[a], fontName="Helvetica-Bold") for a in "lcr"}
    P = lambda t, a, S_=ps: Paragraph(escape(str(t if t is not None else "")), S_[a])
    data = [[P(h, a, hs) for h, _w, a in cols]]
    for i, x in enumerate(ls, 1):
        v = [i, x["date"].strftime("%d-%m-%Y") if x["date"] else "", x["lr_no"], x["frm"], x["to"], x["consignor"], x["consignee"], x["goods"],
             f"{x['pk']:g}" if x["pk"] else "", wprint(x["wt"]), inr(x["tot"]), inr(x["adv"]), inr(x["bal"])]
        data.append([P(t, a) for t, (_h, _w, a) in zip(v, cols)])
    t = truck_totals(ls)
    foot = [f"KUL {t['n']} LR"] + [""] * 7 + [f"{t['pk']:g}", f"{t['kg']:,.0f} kg", inr(t["tot"]), inr(t["adv"]), inr(t["bal"])]
    data.append([P(v, a if j else "l", bs) for j, (v, (_h, _w, a)) in enumerate(zip(foot, cols))])
    tb = Table(data, colWidths=ws, repeatRows=1)
    tb.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.Color(.45, .5, .58)), ("BACKGROUND", (0, 0), (-1, 0), NAVY), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                            ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.Color(.955, .965, .98)]), ("BACKGROUND", (0, -1), (-1, -1), colors.Color(.86, .9, .96)),
                            ("SPAN", (0, -1), (7, -1)), ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    def page(c, doc):
        c.saveState()
        if os.path.exists(LOGO):
            c.drawImage(ImageReader(LOGO), 24, H - 60, 82, 40, preserveAspectRatio=True, anchor="w", mask="auto")
        c.setFillColor(NAVY); c.setFont("Helvetica-Bold", 16); c.drawCentredString(W / 2, H - 34, cfg("COMPANY_NAME"))
        c.setFillColorRGB(.2, .2, .2)
        s_ = 7.8; ad = cfg("COMPANY_ADDRESS").replace("\n", ", ")
        while stringWidth(ad, "Helvetica", s_) > W - 230 and s_ > 5:
            s_ -= 0.2
        c.setFont("Helvetica", s_); c.drawCentredString(W / 2, H - 46, ad)
        c.setFont("Helvetica", 7.8); c.drawCentredString(W / 2, H - 57, f"GSTIN : {cfg('GSTIN')}    Mob. : {cfg('MOBILES')}")
        c.setFillColor(NAVY); c.rect(24, H - 86, W - 48, 20, stroke=0, fill=1)
        c.setFillColorRGB(1, 1, 1); c.setFont("Helvetica-Bold", 11)
        c.drawString(32, H - 80, f"TRUCK REPORT  -  {truck}"); c.drawRightString(W - 32, H - 80, period)
        c.setFillColorRGB(.35, .35, .35); c.setFont("Helvetica", 7)
        c.drawRightString(W - 24, 14, f"Page {doc.page}"); c.drawString(24, 14, "Banaya: " + dt.datetime.now().strftime("%d-%m-%Y %H:%M"))
        c.restoreState()
    bio = io.BytesIO()
    doc = SimpleDocTemplate(bio, pagesize=(W, H), leftMargin=18, rightMargin=18, topMargin=88, bottomMargin=24, title=f"Truck Report {truck}")
    fl = [tb]
    if t["nokg"]:
        fl += [Spacer(1, 5), P(f"Note: {t['nokg']} LR ka weight Fixed / khaali hai, wo kul weight mein nahi juda.", "l")]
    doc.build(fl, onFirstPage=page, onLaterPages=page)
    return bio.getvalue()

def truck_xlsx(truck, ls, period, money=True):
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    from openpyxl.utils import get_column_letter as CL
    thin = Side(style="thin", color="9E9E9E"); box = Border(left=thin, right=thin, top=thin, bottom=thin)
    F = lambda **k: Font(name="Arial", **k); NAVY = "0C1E44"
    heads = ["SN", "Date", "G.R. No.", "From", "To", "Consignor", "Consignee", "Material (maal)", "Packages", "Weight", "Weight (kg)", "Freight (Rs)", "Advance (Rs)", "Balance (Rs)"]
    wd = [6, 12, 17, 22, 22, 28, 28, 34, 10, 13, 13, 14, 14, 14]
    if not money:
        heads, wd = heads[:11], wd[:11]
    nc = len(heads); wb = Workbook(); ws = wb.active; ws.title = "Truck Report"
    for i, w in enumerate(wd, 1):
        ws.column_dimensions[CL(i)].width = w
    for r, (t, sz, col, fill) in enumerate(((cfg("COMPANY_NAME"), 16, NAVY, None), (cfg("COMPANY_ADDRESS").replace("\n", ", "), 9.5, "333333", None),
                                            (f"GSTIN: {cfg('GSTIN')}     |     Mob: {cfg('MOBILES')}", 9, "333333", None),
                                            (f"TRUCK REPORT - {truck}   ({period})", 12.5, "FFFFFF", NAVY)), 1):
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=nc)
        c = ws.cell(r, 1, t); c.font = F(size=sz, bold=r in (1, 4), color=col); c.alignment = Alignment(horizontal="center", vertical="center")
        if fill:
            c.fill = PatternFill("solid", fgColor=fill)
    ws.row_dimensions[1].height = 26; ws.row_dimensions[4].height = 22
    for i, h in enumerate(heads, 1):
        c = ws.cell(6, i, h); c.font = F(size=10, bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor="35528A")
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True); c.border = box
    M = '#,##0.00;-#,##0.00;"-"'
    for n, x in enumerate(ls):
        r = 7 + n
        v = [n + 1, x["date"], x["lr_no"], x["frm"], x["to"], x["consignor"], x["consignee"], x["goods"], x["pk"] or None, x["wt"], x["kg"], x["tot"], x["adv"], f"=L{r}-M{r}"][:nc]
        for i, val in enumerate(v, 1):
            c = ws.cell(r, i, val); c.border = box; c.font = F(size=10)
            c.alignment = Alignment(horizontal="center" if i in (1, 2, 3) else "right" if i >= 9 else "left", vertical="center")
            if isinstance(val, str) and i != 14:
                c.data_type = "s"   # party ke naam '=' se shuru ho to bhi formula na bane
            if i >= 12:
                c.number_format = M
            elif i in (9, 11):
                c.number_format = "#,##0.##" if i == 9 else "#,##0"
        ws.cell(r, 2).number_format = "dd-mm-yyyy"
        _xl_wrap_row(ws, r, [(4, 22), (5, 22), (6, 28), (7, 28), (8, 34)])
    e = 6 + len(ls); r = e + 1
    ws.cell(r, 1, f"KUL {len(ls)} LR"); ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
    for i in [9, 11] + ([12, 13, 14] if money else []):
        ws.cell(r, i, f"=SUM({CL(i)}7:{CL(i)}{e})").number_format = M if i >= 12 else "#,##0.##" if i == 9 else "#,##0"
    for i in range(1, nc + 1):
        c = ws.cell(r, i); c.font = F(size=10, bold=True); c.fill = PatternFill("solid", fgColor="DCE6F5"); c.border = box
        c.alignment = Alignment(horizontal="left" if i == 1 else "right", vertical="center")
    ws.freeze_panes = "A7"; ws.auto_filter.ref = f"A6:{CL(nc)}{e}"; ws.print_title_rows = "6:6"; ws.sheet_view.showGridLines = False
    ws.page_setup.orientation = "landscape"; ws.page_setup.paperSize = ws.PAPERSIZE_A4; ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    bio = io.BytesIO(); wb.save(bio)
    return bio.getvalue()

def truck_page():
    ss = st.session_state
    st.subheader("🚚 Truck Report")
    st.caption("Truck number chunein - us truck mein jitni LR ka maal loaded hai, sab yahan dikhega.")
    try:
        allr = truck_rows()
    except Exception as e:
        st.error(f"LR nahi mil paye: {e}"); return
    if not allr:
        st.info("Abhi kisi LR mein truck number nahi hai. LR banate waqt Truck No. bharein."); return
    cnt = {}
    for r in allr:
        cnt[truck_key(r["truck"])] = cnt.get(truck_key(r["truck"]), 0) + 1
    if ss.get("tr_no") not in cnt:
        ss["tr_no"] = truck_key(allr[-1]["truck"])   # sabse nayi LR wala truck
    truck = st.selectbox("Truck number (type karke dhoondhein, aakhri 4 ank bhi chalenge)", sorted(cnt), key="tr_no", format_func=lambda t: f"{t}  ({cnt[t]} LR)")
    rows = [r for r in allr if truck_key(r["truck"]) == truck]
    dates = sorted({x for x in map(_lr_date, rows) if x}, reverse=True)
    mode = st.radio("Kaunsa load?", ["Aakhri load", "Ek date", "Dates ke beech", "Sab LR"], horizontal=True, key="tr_mode")
    f = lambda x: x.strftime("%d-%m-%Y")
    period = "Sab LR"
    if mode != "Sab LR" and dates:
        a = b = dates[0]
        if mode == "Ek date":
            a = b = st.selectbox("Load ki date", dates, format_func=f, key="tr_date_" + truck)
        elif mode == "Dates ke beech":
            c1, c2 = st.columns(2)
            a = c1.date_input("Kab se", value=dates[-1], format="DD-MM-YYYY", key="tr_a_" + truck)
            b = c2.date_input("Kab tak", value=dates[0], format="DD-MM-YYYY", key="tr_b_" + truck)
            if b < a:
                st.error("'Kab tak' ki date 'Kab se' ke baad honi chahiye."); return
        rows = [r for r in rows if _lr_date(r) and a <= _lr_date(r) <= b]
        period = f(a) if a == b else f"{f(a)} se {f(b)}"
    money = st.checkbox("Freight / Advance / Balance bhi dikhayein (driver ko dena ho to hata dein)", value=True, key="tr_money")
    ls = [truck_line(r) for r in rows]
    if not ls:
        st.info("Is date mein is truck ki koi LR nahi hai."); return
    t = truck_totals(ls)
    st.markdown(f"#### {truck}  ·  {period}")
    m = st.columns(4 if money else 3)
    m[0].metric("Kul LR", t["n"]); m[1].metric("Packages", f"{t['pk']:g}"); m[2].metric("Kul weight", f"{t['kg']:,.0f} kg")
    if money:
        m[3].metric("Balance", "₹ " + inr(t["bal"]).removesuffix(".00"))
    if t["nokg"]:
        st.caption(f"{t['nokg']} LR ka weight Fixed / khaali hai, wo kul weight mein nahi juda.")
    tab = []
    for i, x in enumerate(ls, 1):
        o = {"SN": i, "G.R. No.": x["lr_no"], "Date": f(x["date"]) if x["date"] else "", "Material": x["goods"], "Pkgs": f"{x['pk']:g}" if x["pk"] else "",
             "Weight": x["wt"], "From": x["frm"], "To": x["to"], "Consignor": x["consignor"], "Consignee": x["consignee"]}
        if money:
            o.update({"Freight": inr(x["tot"]), "Advance": inr(x["adv"]), "Balance": inr(x["bal"])})
        tab.append(o)
    pick_table(pd.DataFrame(tab), [A_lr(r) for r in rows], "tb5")
    st.caption(CLICK)
    pdf = truck_pdf(truck, ls, period, money)
    fn = f"Truck_{truck}_{re.sub(r'[^0-9A-Za-z-]+', '_', period)}"
    c1, c2, c3 = st.columns(3)
    c1.download_button("📄 PDF", pdf, file_name=fn + ".pdf", mime="application/pdf", type="primary", **WIDE)
    c2.download_button("📥 Excel", truck_xlsx(truck, ls, period, money), file_name=fn + ".xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", **WIDE)
    with c3:
        print_button(pdf, "🖨️ Print", "ptr")

# ---------- Password (login ID nahi, sirf password) ----------
import secrets as _secrets

def _pw_hash(pw, salt=None):
    salt = salt or _secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), 200_000).hex()
    return f"{salt}${h}"

def _pw_ok(pw, stored):
    try:
        salt, h = stored.split("$", 1)
        return hmac.compare_digest(_pw_hash(pw, salt).split("$", 1)[1], h)
    except Exception:
        return False

def pw_get():
    """Saved password ka hash ('' = abhi password nahi bana). Online ho to Supabase, warna lr.db."""
    sb = _sb()
    if sb:
        import requests
        r = requests.get(sb[0] + f"/rest/v1/{SB_TABLE}?select=data&lr_no=eq.{PW_ROW}", headers=sb[1], timeout=20)
        _chk(r)
        rows = r.json()
        return rows[0]["data"] if rows else ""
    with db() as c:
        r = c.execute("select v from settings where k='APP_PASSWORD_HASH'").fetchone()
    return r[0] if r and r[0] else ""

def pw_set(pw):
    hv = _pw_hash(pw)
    sb = _sb()
    if sb:
        import requests
        h = dict(sb[1]); h["Prefer"] = "resolution=merge-duplicates"
        r = requests.post(sb[0] + f"/rest/v1/{SB_TABLE}?on_conflict=lr_no", headers=h, timeout=20,
                          json={"lr_no": PW_ROW, "data": hv, "updated": dt.datetime.utcnow().isoformat(timespec="seconds") + "Z"})
        _chk(r)
        return
    with db() as c:
        c.execute("insert or replace into settings values('APP_PASSWORD_HASH', ?)", (hv,))

def pw_check(pw, stored):
    """Saved password, ya secrets ka MASTER_PASSWORD (password bhool jaane par)."""
    master = str(S.get("MASTER_PASSWORD", "")).strip()
    return bool(pw) and ((stored and _pw_ok(pw, stored)) or (master and hmac.compare_digest(pw, master)))

def login_gate():
    ss = st.session_state
    if ss.get("auth"):
        return
    try:
        stored = pw_get()
    except Exception as e:
        st.error(f"Password check nahi ho paya: {e}")
        st.stop()
    st.title("🚚 " + (cfg("COMPANY_NAME") or "Voice LR"))
    if not stored:
        st.subheader("🔐 Naya password banayein")
        st.caption("Pehli baar: app ke liye password rakhein. Aage se app kholne par sirf yahi password daalna hoga.")
        with st.form("pw_new"):
            p1 = st.text_input("Naya password", type="password")
            p2 = st.text_input("Password dobara", type="password")
            if st.form_submit_button("✅ Password set karein", type="primary", **WIDE):
                if len(p1) < 4:
                    st.error("Password kam se kam 4 akshar ka rakhein.")
                elif p1 != p2:
                    st.error("Dono password ek jaise nahi hain.")
                else:
                    try:
                        pw_set(p1); ss["auth"] = True; st.rerun()
                    except Exception as e:
                        st.error(f"Password save nahi hua: {e}")
    else:
        st.subheader("🔐 Password daalein")
        with st.form("pw_login"):
            p = st.text_input("Password", type="password")
            if st.form_submit_button("🔓 Kholein", type="primary", **WIDE):
                if pw_check(p, stored):
                    ss["auth"] = True; st.rerun()
                else:
                    st.error("Password galat hai.")
    st.stop()

# ---------- QR viewer: QR scan karne par LR khulta hai ----------
if "lr" in st.query_params or "gr" in st.query_params:
    try:
        if "gr" in st.query_params:
            _no = str(st.query_params["gr"])
            if not hmac.compare_digest(str(st.query_params.get("s", "")), _short_sig(_no)):
                raise ValueError("signature galat")
            _d = lr_get(_no)
            if not _d:
                raise ValueError("LR nahi mili")
        else:
            _d = lr_from_token(str(st.query_params["lr"]))
        st.title("🚚 " + (cfg("COMPANY_NAME") or "LR"))
        st.subheader(f"G.R. No: {_d['lr_no']}")
        _pdf = make_pdf(_d)
        _png = pdf_to_png(_pdf)
        if _png:
            st.image(_png, **WIDE)
        else:
            st.info(f"{_d['frm']} se {_d['to']} | {_d['consignor']} -> {_d['consignee']} | Truck {_d['truck']}")
        st.download_button("📄 LR PDF download karein", _pdf, file_name=pdf_name(_d), mime="application/pdf",
                           **WIDE, type="primary")
    except Exception:
        st.error("Ye LR link sahi nahi hai ya badal diya gaya hai. Nayi QR scan karein.")
    st.stop()


# ---------- Bill QR viewer: QR scan karne par bill khulta hai ----------
if "bill" in st.query_params:
    try:
        _d, _b = bill_from_token(str(st.query_params["bill"]))
        st.title("🧾 " + (cfg("COMPANY_NAME") or "Invoice"))
        st.subheader(f"Invoice No: {_b['inv_no']}  |  LR: {_d['lr_no']}")
        _pdf = make_bill_pdf(_d, _b)
        _png = pdf_to_png(_pdf)
        if _png:
            st.image(_png, **WIDE)
        st.download_button("📄 Bill PDF download karein", _pdf, file_name=bill_pdf_name(_d, _b), mime="application/pdf",
                           **WIDE, type="primary")
    except Exception:
        st.error("Ye bill link sahi nahi hai ya badal diya gaya hai. Nayi QR scan karein.")
    st.stop()

# ---------- SOFTWARE_ACCESS (Secrets): "on" / "off" - poora software chalu ya band ----------
def access_on():
    """Secrets mein SOFTWARE_ACCESS na ho to chalu. off / false / no / 0 / band = band."""
    v = next((v for k, v in S.items() if str(k).strip().upper() == "SOFTWARE_ACCESS"), "on")
    return str(v).strip().lower() not in ("off", "false", "no", "0", "band", "stop", "disabled")

if not access_on():
    st.session_state["auth"] = False      # jo pehle se login hain wo bhi bahar
    st.title("🚚 " + (cfg("COMPANY_NAME") or "Voice LR"))
    st.error("🔒 Software ka access abhi band hai.")
    st.info(str(S.get("ACCESS_MESSAGE") or "Dobara chalu karwane ke liye SSG Softech Solution se sampark karein: 9993199719"))
    st.caption("Aapka saara data surakshit hai.")
    st.stop()

login_gate()

# ---------- UI ----------
init()   # yahan, taaki saare helper functions pehle ban chuke hon (warna agla LR number galat aata tha)
st.title("🎤 बोलकर या फॉर्म भरकर LR बनाएं")
with st.expander("📲 Mobile par icon banayein – baar baar WhatsApp mein link na dhoondhein"):
    st.markdown(
        "Ek baar ye kar lein, phir mobile ki screen par software ka **icon** ban jayega. Us par tap karte hi software seedha khulega.\n\n"
        "**Android (Chrome):**\n"
        "1. Ye software **Chrome** mein kholein (WhatsApp ke andar khula ho to upar ⋮ dabakar **Open in Chrome** chunein).\n"
        "2. Chrome mein upar daayein **⋮ (teen dot)** dabayein.\n"
        "3. **Add to Home screen** (ya *Home screen par jodein*) dabayein, naam rakhein, phir **Add**.\n\n"
        "**iPhone (Safari):**\n"
        "1. Ye software **Safari** mein kholein.\n"
        "2. Neeche **Share ⬆️** button dabayein.\n"
        "3. **Add to Home Screen** chunkar **Add** dabayein.\n\n"
        "💡 Computer par: Chrome mein upar address bar ke paas ⭐ dabakar bookmark kar lein, ya ⋮ → *Cast, save and share* → **Install page as app**."
    )
st.caption(cfg("COMPANY_NAME"))
# ===================== TURANT DELETE + "WAPAS LAAYEIN" + HAR LINE MEIN EDIT / DELETE =====================
# Ek click = delete (kuch poochha nahi jaata). Usi page par "Wapas laayein" se entry jaisi thi waisi hi laut aati hai.
HAS_BTN = hasattr(st.column_config, "ButtonColumn")   # list ke andar button (naya Streamlit)
CLICK = "👉 Har line ke aakhir mein ✏️ Edit aur 🗑️ Delete hai (mobile par list ko side mein khiskayein)." if HAS_BTN else "👆 Line par click karein, neeche Edit aur Delete aayega."
_FULL = {"width": "stretch"} if tuple(int(x) for x in re.findall(r"\d+", st.__version__)[:2]) >= (1, 52) else {"use_container_width": True}

def _can_del():
    return True

def _row_url(sb):
    return sb[0] + "/rest/v1/" + SB_TABLE

def _row_get(key):
    """Database ki ek poori line jaisi hai waisi (na ho to None)."""
    sb = _sb(); key = str(key)
    if sb:
        import requests
        r = requests.get(_row_url(sb), headers=sb[1], params={"select": "lr_no,data,updated", "lr_no": "eq." + key}, timeout=20)
        _chk(r); j = r.json()
        return j[0] if j else None
    with db() as c:
        if key.startswith("__"):
            r = c.execute("select v from settings where k=?", (key,)).fetchone()
            return {"data": r[0]} if r else None
        c.row_factory = sqlite3.Row
        r = c.execute("select * from lr where lr_no=?", (key,)).fetchone()
        return dict(r) if r else None

def _row_put(key, row):
    sb = _sb(); key = str(key)
    if sb:
        import requests
        h = dict(sb[1]); h["Prefer"] = "resolution=merge-duplicates"
        _chk(requests.post(_row_url(sb), headers=h, params={"on_conflict": "lr_no"}, json={"lr_no": key, "data": row["data"], "updated": row["updated"]}, timeout=20))
        return
    with db() as c:
        if key.startswith("__"):
            c.execute("insert or replace into settings(k, v) values(?,?)", (key, row["data"]))
        else:
            ks = list(row)
            c.execute(f"insert or replace into lr({','.join(ks)}) values({','.join('?' * len(ks))})", [row[k] for k in ks])

def _row_del(key):
    sb = _sb(); key = str(key)
    if sb:
        import requests
        h = dict(sb[1]); h["Prefer"] = "return=representation"
        r = requests.delete(_row_url(sb), headers=h, params={"lr_no": "eq." + key}, timeout=20)
        _chk(r)
        if not r.json():
            raise RuntimeError("Supabase ne entry nahi hatayi")
        return
    with db() as c:
        c.execute("delete from settings where k=?" if key.startswith("__") else "delete from lr where lr_no=?", (key,))

def _row_edit(ops, key, fn):
    """Line ka data badlo; purani line 'Wapas laayein' ke liye yaad rakho."""
    r = _row_get(key)
    if not r or not r.get("data"):
        raise RuntimeError(f"{key} nahi mila")
    ops.append((key, r)); d = json.loads(r["data"]); fn(d)
    n = dict(r, data=json.dumps(d, ensure_ascii=False))
    if not str(key).startswith("__"):
        n["updated"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if _sb() else dt.datetime.now().isoformat(timespec="seconds")
    _row_put(key, n)

def _row_drop(ops, key):
    r = _row_get(key)
    if not r:
        raise RuntimeError("ye entry ab list mein nahi hai")
    ops.append((key, r)); _row_del(key)

def _undo_ops(ops):
    for o in reversed(ops):
        if callable(o):
            o()
        else:
            _row_put(*o)

def _fresh():
    """Delete / wapas ke baad har list taaza ho."""
    st.cache_data.clear()
    pass

def _all_lr():
    return lr_all(True)

def _bill_auto(ds):
    """Bill ke wo khaane jo LR se apne aap bharte hain."""
    if not ds:
        return {}
    uniq = lambda vs: ", ".join(dict.fromkeys(str(v) for v in vs if v)); nos = ", ".join(str(x["lr_no"]) for x in ds)
    return {"dn": nos, "disp_doc": nos, "dn_date": str(ds[0].get("date", "")), "vehicle": uniq(x.get("truck", "") for x in ds), "dest": uniq(x.get("to", "") for x in ds)}

def _bill_unlink(inv, lrs, ops):
    pass

def _bill_del(rows, main, ops):
    """Bill hatao. LR rehte hain."""
    n = _norm_no(main["lr_no"]); inv = str((main.get("bill") or {}).get("inv_no", ""))
    for x in rows:
        if _norm_no((x.get("billed_in") or {}).get("lr")) == n:
            _row_edit(ops, x["lr_no"], lambda d: d.pop("billed_in", None))
    _row_edit(ops, main["lr_no"], lambda d: d.pop("bill", None))
    _bill_unlink(inv, [], ops)
    return inv

def _trim(x):
    return f"{x:.2f}".rstrip("0").rstrip(".") if x else ""

def _bill_drop(rows, main, n, ops):
    """Kai LR wale bill se ek LR nikaalo; bill baaki LR ka bana rehta hai. Bill hi hat gaya to uska number lautata hai."""
    b = json.loads(json.dumps(main["bill"])); by = {_norm_no(x["lr_no"]): x for x in rows}; m = _norm_no(main["lr_no"])
    own = "rows" if b.get("rows") else "lines"
    ls = b["rows"] if own == "rows" else bill_lines(main, b)
    keep = [x for x in ls if _norm_no(x.get("lr_no")) != n]
    left = [by[k] for k in dict.fromkeys(_norm_no(x.get("lr_no")) for x in keep) if k in by and (k == m or not by[k].get("bill"))]
    if not keep or not left:
        return _bill_del(rows, main, ops)
    head = main if m != n else left[0]
    if own == "rows":
        b["rows"] = keep
    else:
        was = _bill_auto([by[_norm_no(x.get("lr_no"))] for x in ls if _norm_no(x.get("lr_no")) in by]); now = _bill_auto(left)
        for k, v in now.items():      # haath se badla hua mat chhedo
            if k in b and str(b.get(k) or "").strip().upper() == str(was.get(k) or "").strip().upper():
                b[k] = v
        b["lines"] = keep; b["lrs"] = [str(x.get("lr_no")) for x in keep]
        for k in ("rate", "runit", "descr", "hamali", "extra", "fr", "oth", "pickup"):
            if k in b:
                b[k] = keep[0].get(k, "")
        if "qty" in b:
            b["qty"] = keep[0].get("qty", "") if len(keep) == 1 else qty_total(keep)
        b["amount"] = _trim(round(sum(num(x.get("amount")) + sum(num(x.get(k)) for k in ()) for x in keep), 2))
    h = _norm_no(head["lr_no"])
    for x in [main] if h == m else left if own == "lines" else [head]:
        def fn(d, me=_norm_no(x["lr_no"]) == h):
            if me:
                d["bill"] = b; d.pop("billed_in", None)
            else:
                d.pop("bill", None); d["billed_in"] = {"inv_no": b.get("inv_no", ""), "lr": head["lr_no"]}
        _row_edit(ops, x["lr_no"], fn)
    return ""

def _lr_unlink(n, ops):
    """LR se judi payment / kharcha / challan ka link hatao. Paisa hisab mein rehta hai."""
    return ""

def _bill_of(rows, n):
    """LR n jis bill mein hai, us bill wali LR (ya None)."""
    d = next((x for x in rows if _norm_no(x["lr_no"]) == n), None) or {}
    if (d.get("bill") or {}).get("inv_no"):
        return d
    k = _norm_no((d.get("billed_in") or {}).get("lr"))
    return next((x for x in rows if x.get("bill") and ((k and _norm_no(x["lr_no"]) == k) or
                 any(_norm_no(y.get("lr_no")) == n for y in x["bill"].get("rows") or [] if isinstance(y, dict)))), None)

def _lr_del(no, ops):
    """Ek LR hatao; bill mein ho to bill se bhi nikal jaata hai (akela LR ho to bill bhi)."""
    n = _norm_no(no); d = next((x for x in lr_all() if _norm_no(x["lr_no"]) == n), None)
    if not d:
        raise RuntimeError("ye LR ab list mein nahi hai")
    rows = _all_lr(); more = ""
    me = _row_get(d["lr_no"])
    if not me:
        raise RuntimeError("ye LR ab list mein nahi hai")
    ops.append((d["lr_no"], me))
    main = _bill_of(rows, n)
    if main:
        inv = str(main["bill"].get("inv_no", ""))
        more = f" Uska Bill {inv} bhi delete ho gaya." if _bill_drop(rows, main, n, ops) else f" Bill {inv} ab baaki LR ka hai."
    more += _lr_unlink(n, ops) or ""
    _row_del(d["lr_no"])
    return more

def _party_del(k, ops):
    p = json.loads(kv_get(PARTY_KEY) or "{}")
    if k not in p:
        raise RuntimeError("ye party ab list mein nahi hai")
    rec = p.pop(k); kv_set(PARTY_KEY, json.dumps(p, ensure_ascii=False))
    def back():
        q = json.loads(kv_get(PARTY_KEY) or "{}"); q.setdefault(k, rec); kv_set(PARTY_KEY, json.dumps(q, ensure_ascii=False))
    ops.append(back)
    return f"Party {rec.get('name', k)} delete ho gayi."

def _reg_del(v, ops):
    idx, no = v; rows = json.loads(kv_get(REG_KEY) or "[]")
    if not (0 <= idx < len(rows) and _norm_no(rows[idx].get("lr_no")) == _norm_no(no)):
        idx = next((i for i, r in enumerate(rows) if _norm_no(r.get("lr_no")) == _norm_no(no)), -1)
    if idx < 0:
        raise RuntimeError("ye entry ab register mein nahi hai")
    rec = rows.pop(idx); reg_manual_save(rows); st.session_state["rg_edit"] = None
    def back():
        rs = json.loads(kv_get(REG_KEY) or "[]"); rs.insert(min(idx, len(rs)), rec); reg_manual_save(rs)
    ops.append(back)
    return f"LR {rec.get('lr_no')} register se delete ho gayi."

def _undo_cb():
    ss = st.session_state; u = ss.pop("undo", None)
    if not u:
        return
    try:
        if u["lr"] and _row_get(u["lr"]):
            raise RuntimeError(f"LR {u['lr']} number se nayi LR ban chuki hai")
        _undo_ops(u["ops"]); ss["delmsg"] = ("success", "Wapas aa gaya.")
    except Exception as e:
        ss["undo"] = u; ss["delmsg"] = ("error", f"Wapas nahi aaya: {e}.")
    _fresh(); ss["_tbl_gen"] = ss.get("_tbl_gen", 0) + 1

def _delete_cb(kind, no):
    ss = st.session_state; ops = []; lr = ""
    try:
        if not _can_del():
            raise PermissionError("delete sirf Super Admin kar sakta hai")
        if kind == "bill":
            rows = _all_lr(); main = next((x for x in lr_all(True) if _norm_no(x["lr_no"]) == _norm_no(no) and x.get("bill")), None)
            if not main:
                raise RuntimeError("ye bill ab list mein nahi hai")
            msg = f"Bill {_bill_del(rows, main, ops)} delete ho gaya. Uske LR saved hain."
        elif kind == "party":
            msg = _party_del(no, ops)
            if ss.get("pt_pick") == no:
                ss["pt_pick"] = "__new__"; _pt_load_cb()
        elif kind == "reg":
            msg = _reg_del(no, ops)
        else:
            lr = str(no); msg = f"LR {no} delete ho gaya." + _lr_del(no, ops)
            if _norm_no(ss.get("edit_lr")) == _norm_no(no):
                reset_form()          # form mein khula tha - galti se dobara save na ho
    except Exception as e:
        try:   # beech mein ruka to jo badla tha use wapas karo
            _undo_ops(ops)
        except Exception:
            pass
        _fresh(); ss["delmsg"] = ("error", f"Delete nahi hua: {e}."); return
    _fresh()
    ss["undo"] = {"ops": ops, "msg": msg, "page": ss.get("page"), "lr": lr}
    ss["bill_lr"] = ss["b_for"] = None
    for k in ("b_pick", "lr_pick", "sb_pick", "b_open_no"):
        ss.pop(k, None)
    ss["lr_jump"] = ss["sb_jump"] = ""
    ss["_tbl_gen"] = ss.get("_tbl_gen", 0) + 1   # list ka purana selection hatao

def _del_msg():
    ss = st.session_state
    if "delmsg" in ss:
        k_, t_ = ss.pop("delmsg"); getattr(st, k_)(t_)
    u = ss.get("undo")
    if u and u["page"] != ss.get("page"):
        ss.pop("undo"); u = None
    if u:
        c1, c2 = st.columns([3, 1])
        c1.success("🗑️ " + u["msg"]); c2.button("↩️ Wapas laayein", key="undo_btn", on_click=_undo_cb, **_FULL)

def delete_ui(kind, no, label, note="", k=""):
    """Ek click = turant delete."""
    if _can_del():
        st.button(f"🗑️ {label} Delete karein", key=f"del_{kind}_{no}{k}", help=note or None, on_click=_delete_cb, args=(kind, no), **_FULL)

def _tbl_sig(df):
    """List badalte hi purana click hat jaaye - warna wahi line number doosri entry par lag jaata."""
    return f"{hashlib.md5(df.to_csv(index=False).encode('utf-8')).hexdigest()[:12]}_{st.session_state.get('_tbl_gen', 0)}"

def _click_wins(sel, jump, last):
    """List mein nayi line par click hua to upar likha purana number hata do."""
    ss = st.session_state
    if sel and sel != ss.get(last):
        ss[jump] = ""
    ss[last] = list(sel or [])

def _row_cb(ck, acts, which):
    c = st.session_state.get(ck)
    x = acts[c["row"]].get(which) if c and c["row"] < len(acts) else None
    if x and which == "d":
        _delete_cb(*x)
    elif x:
        x[0](*x[1])

def act_cols(df, acts, key):
    """Har line ke aakhir mein Edit aur Delete button. acts[i] = {"e": (function, args), "d": (kind, no)}, na ho to None."""
    sig = f"{key}_{_tbl_sig(df)}"
    if not HAS_BTN:
        return df, {}, sig
    df = df.copy(); cc = {}
    for w, h, lab in (("e", "Edit", "✏️ Edit"), ("d", "Delete", "🗑️ Delete")):
        if w == "d" and not _can_del() or not any(x and x.get(w) for x in acts):
            continue
        df[h] = [lab if x and x.get(w) else None for x in acts]
        cc[h] = st.column_config.ButtonColumn(h, width=92, type="secondary", key=f"{w}_{sig}", on_click=_row_cb, args=(f"{w}_{sig}", [x or {} for x in acts], w))
    return df, cc, sig

def pick_table(df, acts, key):
    acts = list(acts); d, cc, sig = act_cols(df, acts, key)
    if HAS_BTN:
        st.dataframe(d, hide_index=True, column_config=cc, key=sig, **_FULL)
        return
    try:      # purana Streamlit: chuni hui line ke button neeche
        ev = st.dataframe(d, hide_index=True, on_select="rerun", selection_mode="single-row", key=sig, **_FULL)
        s = list(ev.selection.rows) if ev is not None else []
    except TypeError:
        st.dataframe(d, hide_index=True, **_FULL); s = []
    x = acts[s[0]] if s and s[0] < len(acts) else None
    if x:
        c1, c2 = st.columns(2)
        if x.get("e"):
            c1.button("✏️ Edit", key="re_" + key, on_click=x["e"][0], args=x["e"][1], **_FULL)
        if x.get("d") and _can_del():
            c2.button("🗑️ Delete", key="rd_" + key, on_click=_delete_cb, args=x["d"], **_FULL)

def sel_table(df, acts, key):
    """Edit / Delete wali list jisme line par click karke bhi chun sakte hain. Chuni hui rows lautata hai."""
    st.caption(CLICK)
    try:
        d, cc, sig = act_cols(df, list(acts), key)
        ev = st.dataframe(d, hide_index=True, on_select="rerun", selection_mode="single-row", key=sig, column_config=cc, **_FULL)
        return list(ev.selection.rows) if ev is not None else []
    except TypeError:   # bahut purana Streamlit
        st.dataframe(df, hide_index=True, **_FULL)
        return []

def A_lr(r):
    return {"e": (edit_lr_cb, (r,)), "d": ("lr", str(r["lr_no"]))} if r else None

def A_bill(r):
    return {"e": (open_bill_cb, (r["lr_no"],)), "d": ("bill", str(r["lr_no"]))}

def _pt_edit_cb(k):
    ss = st.session_state; ss["pt_pick"] = k; _pt_load_cb()
    ss["delmsg"] = ("info", f"✏️ {ss.get('pt_name') or 'Party'}: neeche form mein khul gayi hai. Badalkar Save karein.")

def A_party(k):
    return {"e": (_pt_edit_cb, (k,)), "d": ("party", k)}

def _reg_edit_cb(r):
    ss = st.session_state; ss["rg_edit"] = r["idx"]
    try:
        ss["rg_date"] = dt.date.fromisoformat(r["date"])
    except ValueError:
        pass
    for k, f in (("rg_lr", "lr_no"), ("rg_cnor", "consignor"), ("rg_cnee", "consignee"), ("rg_frm", "frm"), ("rg_place_to", "to"), ("rg_truck", "truck")):
        ss[k] = str(r.get(f, "") or "")
    ss["delmsg"] = ("info", f"✏️ LR {r.get('lr_no')}: form mein khul gayi hai. Badalkar 'Badlav save karein' dabayein.")

def _reg_put(rows, new):
    """Edit chal raha ho to wahi entry badlo, warna nayi jodo."""
    ed = st.session_state.get("rg_edit")
    if ed is not None and 0 <= ed < len(rows):
        rows[ed] = {**rows[ed], **{k: v for k, v in new.items() if k not in ("branch", "br")}}
    else:
        rows.append(new)

def A_regs(rows):
    by = {_norm_no(x["lr_no"]): x for x in lr_all()}
    return [{"e": (_reg_edit_cb, (dict(r),)), "d": ("reg", (r["idx"], str(r["lr_no"])))} if r.get("src") == "Form" else A_lr(by.get(_norm_no(r["lr_no"]))) for r in rows]

# ===================== REPORTS: PDF + EXCEL =====================
# Har report wahi data dikhati hai jo software mein pehle se hai. table = {"title", "heads": [(naam, chaudai, kism)], "rows", "total"}
# kism: t = likha hua, d = date, c = beech mein, n = ginti, r = rakam. total = True ho to n / r ka jod neeche.
_XL = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

def _rk_txt(v, k):
    if v is None or v == "":
        return ""
    if isinstance(v, dt.date):
        return v.strftime("%d-%m-%Y")
    if k == "r" and isinstance(v, (int, float)):
        return inr(v)
    if k == "n" and isinstance(v, (int, float)):
        return f"{v:,.3f}".rstrip("0").rstrip(".") if v % 1 else f"{int(v)}"
    return re.sub(r"\s*\n\s*", ", ", str(v)).replace("→", "-").replace("₹", "Rs ").replace("–", "-").replace("\u200b", "").strip()

def _rk_total(t):
    out = []
    for i, (_h, _w, k) in enumerate(t["heads"]):
        vs = [r[i] for r in t["rows"] if isinstance(r[i], (int, float))]
        out.append(round(sum(vs), 2) if k in "nr" and vs and _h not in t.get("nosum", ()) else "")
    if out and out[0] == "":
        out[0] = "TOTAL"
    return out

def _rk_head():
    g = lambda k: str(cfg(k) or "").strip()
    return g("COMPANY_NAME"), re.sub(r"\s*\n\s*", ", ", g("COMPANY_ADDRESS")), " | ".join(x for x in (f"GSTIN: {g('GSTIN')}" if g("GSTIN") else "", f"Mob: {g('MOBILES')}" if g("MOBILES") else "") if x)

def _rk_uni(items):
    """Hindi / Gujarati likhawat: har alag shabd-samuh ek chhote page par, font ek hi baar. items = [(html, chaudai, unchai)]"""
    try:
        import pymupdf as mu
    except ImportError:
        import fitz as mu
    buf = io.BytesIO(); wr = mu.DocumentWriter(buf)
    for h, w, ht in items:
        rc = mu.Rect(0, 0, w, ht + 2); dev = wr.begin_page(rc); t = mu.Story(h, user_css="body{margin:0;padding:0}", em=8); t.place(mu.Rect(0, 2, w, ht + 2)); t.draw(dev); wr.end_page()
    wr.close(); d = mu.open("pdf", buf.getvalue())
    return mu, d

@st.cache_data(ttl=900, max_entries=30, show_spinner=False)
def _rk_pdf(head, title, sub, tables, metrics):
    from html import escape
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen import canvas
    wide = max(sum(h[1] for h in t["heads"]) for t in tables) > 560
    W, H = (842, 595) if wide else (595, 842)
    M, SZ, LH = 24, 7.8, 10.2
    buf = io.BytesIO(); C = canvas.Canvas(buf, pagesize=(W, H)); C.setTitle(title); S_ = {"y": 0.0, "n": 0}; late, wm, lm = [], {}, {}
    DARK, SOFT, ZEB, LINE = (.17, .24, .36), (.88, .91, .95), (.97, .975, .985), (.72, .75, .8)
    def lat(s):
        if s not in lm:
            lm[s] = all(ord(ch) < 256 for ch in s)
        return lm[s]
    def tw(s, sz, b):
        k = (s, sz, b)
        if k not in wm:
            wm[k] = stringWidth(s, "Helvetica-Bold" if b else "Helvetica", sz) if lat(s) else len(s) * sz * .56
        return wm[k]
    def wrap(s, w, sz, b):
        if not s or tw(s, sz, b) <= w:
            return [s]
        out, cur = [], ""
        for word in s.split(" "):
            if tw((cur + " " + word).strip(), sz, b) <= w:
                cur = (cur + " " + word).strip(); continue
            if cur:
                out.append(cur)
            while tw(word, sz, b) > w and len(word) > 1:      # lamba shabd tod do
                k = len(word) - 1
                while k > 1 and tw(word[:k], sz, b) > w:
                    k -= 1
                out.append(word[:k]); word = word[k:]
            cur = word
        return out + ([cur] if cur else [])
    def put(x, y, w, lines, sz, b=False, al="l", col=(0, 0, 0)):
        """y = pehli line ka upar"""
        if all(map(lat, lines)):
            C.setFillColorRGB(*col); C.setFont("Helvetica-Bold" if b else "Helvetica", sz)
            for i, s in enumerate(lines):
                k = tw(s, sz, b); C.drawString(x if al == "l" else x + (w - k) / 2 if al == "c" else x + w - k, H - (y + sz + i * sz * 1.3), s)
        else:
            late.append((S_["n"] - 1, x, y - 1, (f'<p style="margin:0;font-family:sans-serif;font-size:{sz}px;line-height:1.15;{"font-weight:bold;" if b else ""}text-align:{dict(l="left", c="center", r="right")[al]};color:rgb({",".join(str(int(v * 255)) for v in col)})">{escape(" ".join(lines))}</p>', round(w, 1), round(len(lines) * sz * 1.35 + 6, 1))))
    def box(x, y, w, h, fill=None, line=LINE):
        C.setStrokeColorRGB(*line); C.setLineWidth(.5)
        if fill:
            C.setFillColorRGB(*fill)
        C.rect(x, H - y - h, w, h, stroke=1, fill=1 if fill else 0)
    def close():
        if S_["n"]:
            put(M, H - 20, W - 2 * M, [f"Page {S_['n']}"], 7, al="r", col=(.4, .4, .4)); put(M, H - 20, W - 2 * M, [title], 7, col=(.4, .4, .4)); C.showPage()
    def page():
        close(); S_["n"] += 1; S_["y"] = 22
    page()
    put(M, S_["y"], W - 2 * M, [head[0].upper()], 17, True, "c", DARK); S_["y"] += 24
    for s in head[1:]:
        if s:
            ls = wrap(s, W - 2 * M, 8, False); put(M, S_["y"], W - 2 * M, ls, 8, al="c"); S_["y"] += 11 * len(ls)
    S_["y"] += 5; box(M, S_["y"], W - 2 * M, 21, DARK, DARK)
    put(M + 7, S_["y"] + 4, (W - 2 * M) * .6, [title.upper()], 11, True, col=(1, 1, 1)); put(M + (W - 2 * M) * .5, S_["y"] + 5, (W - 2 * M) * .5 - 7, wrap(sub, (W - 2 * M) * .5 - 7, 9, True)[:1], 9, True, "r", (1, 1, 1)); S_["y"] += 27
    if metrics:
        w = (W - 2 * M) / len(metrics)
        for i, (a, v) in enumerate(metrics):
            box(M + i * w, S_["y"], w, 31, SOFT); put(M + i * w, S_["y"] + 4, w, [str(a)], 7.5, al="c"); put(M + i * w, S_["y"] + 14, w, [v if isinstance(v, str) else "Rs " + inr(v)], 11, True, "c", (.72, .1, .1) if not isinstance(v, str) and v < 0 else (0, 0, 0))
        S_["y"] += 38
    for t in tables:
        hs = t["heads"]; k = (W - 2 * M) / sum(h[1] for h in hs); ws = [h[1] * k for h in hs]; sz = SZ if k >= .8 else max(5.8, SZ * k / .8); lh = sz * 1.31      # bahut column = chhote akshar
        need = [tw("00-00-0000", sz, False) + 6.5 if h[2] == "d" else 0 for h in hs]; short = sum(max(0, n - w) for n, w in zip(need, ws)); free = sum(w for n, w, h in zip(need, ws, hs) if h[2] == "t") or 1      # date ek hi line mein
        ws = [max(n, w) if n else w - short * w / free if h[2] == "t" else w for n, w, h in zip(need, ws, hs)]; al = [dict(r="r", n="r", d="c", c="c").get(h[2], "l") for h in hs]
        def header():
            ls = [wrap(h[0], w - 5, sz, True) for h, w in zip(hs, ws)]; hh = max(map(len, ls)) * lh + 6; x = M
            for l_, w in zip(ls, ws):
                box(x, S_["y"], w, hh, DARK); put(x + 2.5, S_["y"] + 2.5, w - 5, l_, sz, True, "c", (1, 1, 1)); x += w
            S_["y"] += hh
        if S_["y"] > H - 95:
            page()
        if t.get("title"):
            put(M, S_["y"], W - 2 * M, [t["title"]], 10, True, col=DARK); S_["y"] += 16
        header()
        body = [(r, False) for r in t["rows"]] + ([(_rk_total(t), True)] if t.get("total") and t["rows"] else [])
        if not t["rows"]:
            put(M, S_["y"] + 5, W - 2 * M, ["Is samay mein koi entry nahi."], 8.5); S_["y"] += 20
        for n, (r, tot) in enumerate(body):
            ls = [wrap(_rk_txt(v, h[2]), w - 5, sz, tot) for v, h, w in zip(r, hs, ws)]; hh = max(max(map(len, ls)), 1) * lh + 4.5
            if S_["y"] + hh > H - 30:
                page(); header()
            x = M
            for i, (l_, w) in enumerate(zip(ls, ws)):
                box(x, S_["y"], w, hh, SOFT if tot else ZEB if n % 2 else None)
                put(x + 2.5, S_["y"] + 1.5, w - 5, l_, sz, tot, al[i], (.72, .1, .1) if hs[i][2] == "r" and isinstance(r[i], (int, float)) and r[i] < 0 else (0, 0, 0)); x += w
            S_["y"] += hh
        S_["y"] += 13
    close(); C.save()
    if not late:
        return buf.getvalue()
    uq = list(dict.fromkeys(x[3] for x in late)); mu, src = _rk_uni(uq); ix = {u: i for i, u in enumerate(uq)}; doc = mu.open("pdf", buf.getvalue())
    for pn, x, y, it in late:
        if ix[it] < src.page_count:
            doc[pn].show_pdf_page(mu.Rect(x, y, x + it[1], y + it[2] + 2), src, ix[it])
    try:
        doc.subset_fonts()
    except Exception:
        pass
    return doc.tobytes(garbage=3, deflate=True)

@st.cache_data(ttl=900, max_entries=30, show_spinner=False)
def _rk_xlsx(head, title, sub, tables, metrics):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter as GL
    s_ = Side(style="thin", color="B5BBC6"); bx = Border(left=s_, right=s_, top=s_, bottom=s_); F = lambda **k: Font(name="Arial", **k)
    wb = Workbook(); wb.remove(wb.active); used = set()
    def text(c, v):
        c.value = v
        if isinstance(v, str):
            c.data_type = "s"      # naam formula na ban jaaye
    for t in tables:
        nm = re.sub(r"[\[\]:*?/\\']", " ", t.get("sheet") or t.get("title") or title)[:28].strip() or "Report"; b, i = nm, 2
        while nm.lower() in used:
            nm = f"{b[:25]} {i}"; i += 1
        used.add(nm.lower()); ws = wb.create_sheet(nm); hs = t["heads"]; nc = max(len(hs), 2)
        top = [(head[0].upper(), 15, True), (head[1], 9, False), (head[2], 9, False), (f"{title.upper()}   ({sub})" if sub else title.upper(), 11.5, True)] + ([(t["title"], 10.5, True)] if t.get("title") and t["title"].upper() != title.upper() else [])
        for r, (v, sz, bold) in enumerate(top, 1):
            ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=nc); c = ws.cell(r, 1); text(c, v); c.font = F(size=sz, bold=bold); c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            ws.row_dimensions[r].height = 24 if r == 1 else 17
        r0 = len(top) + 1
        for i, (h, w, _k) in enumerate(hs, 1):
            c = ws.cell(r0, i); text(c, h); c.font = F(size=10, bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor="2B3D5C"); c.border = bx; c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            ws.column_dimensions[GL(i)].width = max(9, w / 5.2)
        ws.row_dimensions[r0].height = 30
        n = r0
        for row in t["rows"]:
            n += 1
            for i, v in enumerate(row, 1):
                k = hs[i - 1][2]; c = ws.cell(n, i); text(c, None if v == "" else v); c.border = bx; c.font = F(size=10)
                c.alignment = Alignment(vertical="center", wrap_text=k == "t", horizontal="center" if k in "cd" else "right" if k in "nr" else None)
                c.number_format = {"r": "#,##0.00", "n": "#,##0.###", "d": "dd-mm-yyyy"}.get(k, "@")
                if k == "n" and isinstance(v, (int, float)) and not v % 1:
                    c.number_format = "#,##0"
        if t.get("total") and t["rows"]:
            for i, v in enumerate(_rk_total(t), 1):
                c = ws.cell(n + 1, i); c.border = bx; c.font = F(size=10, bold=True); c.fill = PatternFill("solid", fgColor="E1E7F0")
                if isinstance(v, (int, float)):
                    c.value = f"=SUM({GL(i)}{r0 + 1}:{GL(i)}{n})"; c.number_format = "#,##0.00" if hs[i - 1][2] == "r" else "#,##0.###" if v % 1 else "#,##0"
                elif v:
                    text(c, v)
        ws.freeze_panes = f"A{r0 + 1}"; ws.page_setup.paperSize = 9; ws.page_setup.orientation = "landscape" if len(hs) > 7 else "portrait"
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0; ws.sheet_properties.pageSetUpPr.fitToPage = True; ws.print_title_rows = f"{r0}:{r0}"
        if t["rows"]:
            ws.auto_filter.ref = f"A{r0}:{GL(len(hs))}{n}"
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()

def rk_buttons(title, sub, tables, metrics=(), key="rk", xl=True):
    """PDF + Excel download button."""
    fn = re.sub(r"[\s\\/:*?\"<>|&%#.,()=]+", "_", f"{title}_{sub}").strip("_")[:90]; cs = st.columns(2) if xl else [st]
    a = (_rk_head(), title, sub, tables, tuple(metrics))
    try:
        cs[0].download_button("📄 PDF download karein", _rk_pdf(*a), file_name=fn + ".pdf", mime="application/pdf", type="primary", key=key + "_pdf", **_FULL)
    except Exception as e:
        cs[0].error(f"PDF nahi bani: {e}")
    if xl:
        cs[1].download_button("📥 Excel download karein", _rk_xlsx(*a), file_name=fn + ".xlsx", mime=_XL, key=key + "_xl", **_FULL)

def rk_show(title, sub, tables, metrics=(), key="rk"):
    """Report screen par + PDF / Excel button."""
    if metrics:
        for c, (n, v) in zip(st.columns(len(metrics)), metrics):
            c.metric(n, v if isinstance(v, str) else f"₹ {inr(v)}")
    rk_buttons(title, sub, tables, metrics, key)
    for i, t in enumerate(tables):
        if t.get("title"):
            st.markdown(f"**{t['title']}**")
        if not t["rows"]:
            st.info("Is samay mein koi entry nahi."); continue
        rows = t["rows"] + ([_rk_total(t)] if t.get("total") else [])
        st.dataframe(pd.DataFrame([[_rk_txt(v, h[2]) for v, h in zip(r, t["heads"])] for r in rows], columns=[h[0] for h in t["heads"]]), hide_index=True, key=f"{key}_{i}", **_FULL)

def rk_df_table(df, title="", total=True):
    """DataFrame se report table: number wale khaane = rakam."""
    hs = []
    for c in df.columns:
        num_ = pd.api.types.is_numeric_dtype(df[c]); ln = max([len(str(c))] + [min(len(_rk_txt(v, "r" if num_ else "t")), 34) for v in df[c]])
        hs.append((str(c), max(38, ln * 4.6), ("n" if pd.api.types.is_integer_dtype(df[c]) else "r") if num_ else "t"))
    return {"title": title, "nosum": ("Din",), "heads": hs, "rows": [[None if v is None or v != v else v.item() if hasattr(v, "item") else v for v in r] for r in df.itertuples(index=False)], "total": total and any(h[2] in "nr" for h in hs)}

def _rk_ft(r):
    return re.sub(r"[^a-z]", "", str(r.get("ftype") or "").lower())

def _rk_tot(r):
    return round(float(lr_total(r)), 2)

def _rk_got(r):
    """LR par mila paisa: advance; Paid LR = poora."""
    a = num(r.get("advance"))
    return max(a, _rk_tot(r)) if _rk_ft(r) in ("paid", "prepaid") else a

def _rk_goods(r):
    d = str(r.get("descr") or "").strip()
    return d or ", ".join(dict.fromkeys(str(i.get("descr") or "").strip() for i in r.get("items") or [] if str(i.get("descr") or "").strip()))

def _rk_pk(r):
    return sum(num(i.get("packages")) for i in r.get("items") or []) if r.get("items") else num(r.get("packages"))

def _rk_no(r):
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", str(r.get("lr_no") or ""))]

def _rk_period(key, first="Is mahina", every=False):
    """(kab se, kab tak) - na bane to None"""
    today = dt.date.today(); fy0 = today.year - (today.month < 4)
    o = ["Is mahina", "Mahina chunein", "Financial year", "Apni dates"] + (["Shuru se aaj tak"] if every else [])
    m = st.radio("Kis samay ki report?", o, index=o.index(first), horizontal=True, key=key + "m")
    if m == "Is mahina":
        return today.replace(day=1), today
    if m == "Mahina chunein":
        ms = [dt.date(today.year + (today.month - 1 - k) // 12, (today.month - 1 - k) % 12 + 1, 1) for k in range(36)]
        a = st.selectbox("Mahina", ms, format_func=lambda x: x.strftime("%B %Y"), key=key + "mm")
        return a, dt.date(a.year + a.month // 12, a.month % 12 + 1, 1) - dt.timedelta(days=1)
    if m == "Financial year":
        y = st.selectbox("Financial year", [fy0 - k for k in range(5)], format_func=lambda y: f"{y}-{str(y + 1)[2:]}", key=key + "fy")
        return dt.date(y, 4, 1), dt.date(y + 1, 3, 31)
    if m == "Apni dates":
        c1, c2 = st.columns(2)
        a = c1.date_input("Kab se", value=today.replace(day=1), format="DD-MM-YYYY", key=key + "a"); z = c2.date_input("Kab tak", value=today, format="DD-MM-YYYY", key=key + "z")
        if z < a:
            st.error("'Kab tak' ki date 'Kab se' ke baad honi chahiye."); return None
        return a, z
    return dt.date(2000, 1, 1), dt.date(2100, 1, 1)

def _rk_sub(p):
    return "Shuru se aaj tak" if p[0].year == 2000 else f"{p[0]:%d-%m-%Y} se {p[1]:%d-%m-%Y}"

def _rk_iso(x):
    try:
        return dt.date.fromisoformat(str(x)[:10])
    except ValueError:
        return None

# ---------- LR list ----------
def _rk_nb(t):
    """LR ka baaki = total - advance"""
    if not False:
        return t
    ix = [i for i, h in enumerate(t["heads"]) if h[0] != "Baaki Rs"]
    return {**t, "heads": [("LR par mila Rs" if h[0] == "Mila Rs" else h[0], *h[1:]) for h in t["heads"] if h[0] != "Baaki Rs"], "rows": [[r[i] for i in ix] for r in t["rows"]]}

def rk_lr_table(rows, title="LR list"):
    return _rk_nb({"title": title, "total": True, "heads": [("Date", 54, "d"), ("LR No", 48, "t"), ("Consignor", 116, "t"), ("Consignee", 118, "t"), ("From", 62, "t"), ("To", 62, "t"), ("Truck", 66, "t"), ("Maal", 84, "t"), ("Pkgs", 34, "n"), ("Weight", 46, "t"),
            ("Bhada type", 42, "c"), ("Total Rs", 62, "r"), ("Mila Rs", 58, "r"), ("Baaki Rs", 62, "r")],
            "rows": [[_lr_date(r) or "", str(r["lr_no"]), r.get("consignor", ""), r.get("consignee", ""), r.get("frm", ""), r.get("to", ""), str(r.get("truck") or "").upper(), _rk_goods(r), _rk_pk(r), wtxt(r), str(r.get("ftype") or ""),
                      _rk_tot(r), _rk_got(r), round(_rk_tot(r) - _rk_got(r), 2)] for r in sorted(rows, key=lambda r: (_lr_date(r) or dt.date.max, _rk_no(r)))]})

def rk_lr_day(rows):
    by, bm = {}, {}
    for r in rows:
        d = _lr_date(r)
        if d:
            for g, k in ((by, d), (bm, d.replace(day=1))):
                x = g.setdefault(k, [0, 0.0, 0.0]); x[0] += 1; x[1] += _rk_tot(r); x[2] += _rk_got(r)
    H = lambda n, k: [(n, 90, k), ("LR", 50, "n"), ("Total Rs", 100, "r"), ("Mila Rs", 100, "r"), ("Baaki Rs", 100, "r")]
    f = lambda v: [v[0], round(v[1], 2), round(v[2], 2), round(v[1] - v[2], 2)]
    return [_rk_nb(t) for t in [{"title": "Month-wise", "total": True, "heads": H("Mahina", "t"), "rows": [[k.strftime("%B %Y")] + f(v) for k, v in sorted(bm.items())]},
            {"title": "Day-wise", "total": True, "heads": H("Date", "d"), "rows": [[k] + f(v) for k, v in sorted(by.items())]}]]

def rk_lr_pdf(rows, a, z, key="rklr"):
    """Purani LR report ke saath PDF button."""
    rk_buttons("LR Report", _rk_sub((a, z)), rk_lr_day(rows) + [rk_lr_table(rows)], (), key, xl=False)

def rk_reg_pdf(rows, period, key="rkreg"):
    rk_buttons("LR Register", period, [{"title": "", "heads": [("SN", 26, "n"), ("Date", 54, "d"), ("LR No", 56, "t"), ("Consignor", 150, "t"), ("Consignee", 150, "t"), ("From", 76, "t"), ("To", 76, "t"), ("Truck No", 74, "t")],
                "rows": [[i + 1, _rk_iso(r.get("date")) or str(r.get("date") or ""), str(r.get("lr_no", "")), r.get("consignor", ""), r.get("consignee", ""), r.get("frm", ""), r.get("to", ""), str(r.get("truck") or "").upper()] for i, r in enumerate(rows)]}], (), key, xl=False)

# ---------- Invoice report ----------
def _rk_calc(b):
    """(rakam GST ke bina, GST, GST kaun bharega, bill total)"""
    rate, _i, taxable, tax, grand = tax_calc(b); m = tax_mode(b.get("tax")); return round(taxable, 2), round(tax, 2) if m.startswith("FCM") else 0.0, "" if m == "NONE" or not rate else f"RCM {rate:g}%" if m.startswith("RCM") else f"{rate:g}%", round(grand, 2)

def _rk_blrs(r, b):
    return [str(x) for x in (b.get("lrs") or [y.get("lr_no") for y in b.get("rows") or b.get("lines") or [] if isinstance(y, dict)]) if str(x or "").strip()] or [str(r["lr_no"])]

def rk_invoice():
    st.subheader("🧾 Invoice Report")
    p = _rk_period("rki_")
    if not p:
        return
    rows = [(r, r["bill"], _rk_iso(r["bill"].get("inv_date")) or _lr_date(r)) for r in lr_all(True) if (r.get("bill") or {}).get("inv_no")]
    rows = sorted([x for x in rows if x[2] and p[0] <= x[2] <= p[1]], key=lambda x: (x[2], _rk_no({"lr_no": x[1]["inv_no"]})))
    ps = {}
    for _r, b, _d in rows:
        ps.setdefault(_pkey(b.get("buyer")), str(b.get("buyer") or "").strip())
    who = st.selectbox("Party", [""] + sorted(ps, key=lambda k: ps[k].lower()), key="rki_p", format_func=lambda k: ps.get(k, "Sabhi party"))
    if who:
        rows = [x for x in rows if _pkey(x[1].get("buyer")) == who]
    T, by, bm = [], {}, {}
    for r, b, d in rows:
        amt, gst, how, tot = _rk_calc(b); T.append([str(b["inv_no"]), d, str(b.get("buyer") or ""), str(b.get("buyer_gstin") or ""), ", ".join(_rk_blrs(r, b)), amt, gst, how, tot])
        for g, k in ((by, _pkey(b.get("buyer"))), (bm, d.replace(day=1))):
            x = g.setdefault(k, [0, 0.0, 0.0, 0.0]); x[0] += 1; x[1] += amt; x[2] += gst; x[3] += tot
    f = lambda v: [v[0]] + [round(y, 2) for y in v[1:]]
    H = [("Bill", 45, "n"), ("Rakam Rs", 90, "r"), ("GST Rs", 80, "r"), ("Bill Total Rs", 95, "r")]
    ts = [{"title": "Invoice list", "total": True, "heads": [("Invoice No", 66, "t"), ("Date", 54, "d"), ("Party (Bill to)", 150, "t"), ("GSTIN", 92, "t"), ("LR No", 96, "t"), ("Rakam Rs", 74, "r"), ("GST Rs", 62, "r"), ("GST", 58, "c"), ("Bill Total Rs", 78, "r")], "rows": T},
          {"title": "Party-wise", "total": True, "heads": [("Party", 220, "t")] + H, "rows": [[ps[k]] + f(v) for k, v in sorted(by.items(), key=lambda x: -x[1][3])]},
          {"title": "Month-wise", "total": True, "heads": [("Mahina", 220, "t")] + H, "rows": [[k.strftime("%B %Y")] + f(v) for k, v in sorted(bm.items())]}]
    rk_show("Invoice Report" + (f" - {ps[who]}" if who else ""), _rk_sub(p), ts if T else ts[:1], (("Kul bill", str(len(T))), ("Rakam (bina GST)", round(sum(x[5] for x in T), 2)), ("GST", round(sum(x[6] for x in T), 2)), ("Bill Total", round(sum(x[8] for x in T), 2))), "rki")
    if any(str(x[7]).startswith("RCM") for x in T):
        st.caption("RCM wala GST party khud bharti hai, isliye wo Bill Total mein nahi juda.")

# ---------- Consignor / Consignee ledger aur party-wise baaki ----------
def _rk_payer(r):
    return str(r.get("consignee" if _rk_ft(r) == "topay" else "consignor") or r.get("consignor") or r.get("consignee") or "").strip()

def _rk_book():
    """Har entry: party, date, LR/Bill, vivran, rakam (Dr), mila (Cr). Bill bana ho to bill wali party aur bill ki rakam, warna To Pay = consignee, baaki = consignor."""
    rows = lr_all(True); ent, billed = [], {}
    for r in rows:
        b = r.get("bill") or {}
        if not b.get("inv_no"):
            continue
        amt, _g, _h, tot = _rk_calc(b); ls = [x for x in b.get("lines") or b.get("rows") or [] if isinstance(x, dict)]
        w = {_norm_no(x.get("lr_no")): num(x.get("amount")) for x in ls}; nos = _rk_blrs(r, b)
        for n in nos:
            k = _norm_no(n); billed[k] = {"party": str(b.get("buyer") or "").strip(), "inv": str(b["inv_no"]), "amt": round(tot * w[k] / sum(w.values()), 2) if sum(w.values()) and k in w else round(tot / len(nos), 2)}
        ent.append({"party": str(b.get("buyer") or "").strip(), "date": _rk_iso(b.get("inv_date")) or _lr_date(r) or dt.date.today(), "o": 0, "no": f"Bill {b['inv_no']}", "txt": "LR " + ", ".join(nos), "dr": tot, "cr": 0.0})
        if num(b.get("amt_recd")):
            ent.append({"party": str(b.get("buyer") or "").strip(), "date": _rk_iso(b.get("inv_date")) or _lr_date(r) or dt.date.today(), "o": 2, "no": f"Bill {b['inv_no']}", "txt": "Bill par mila", "dr": 0.0, "cr": num(b["amt_recd"])})
    for r in rows:
        k = _norm_no(r["lr_no"]); b = billed.get(k); d = _lr_date(r) or dt.date.today(); due = b["amt"] if b else _rk_tot(r); who = b["party"] if b else _rk_payer(r)
        way = f"{r.get('frm', '')} - {r.get('to', '')}".strip(" -"); txt = " | ".join(x for x in (way, str(r.get("truck") or "").upper(), _rk_goods(r)) if x)
        if not b and due:
            ent.append({"party": who, "date": d, "o": 0, "no": f"LR {r['lr_no']}", "txt": txt, "dr": due, "cr": 0.0})
        got = max(num(r.get("advance")), due) if _rk_ft(r) in ("paid", "prepaid") else num(r.get("advance"))
        if got:
            ent.append({"party": who, "date": d, "o": 1, "no": f"LR {r['lr_no']}", "txt": "Bhada mila (Paid)" if _rk_ft(r) in ("paid", "prepaid") else "LR par advance mila", "dr": 0.0, "cr": got})
    return rows, ent, billed

def _rk_names(rows, role):
    out = {}
    for r in rows:
        for n in ([r.get("consignor")] if role != "Consignee" else []) + ([r.get("consignee")] if role != "Consignor" else []) + ([(r.get("bill") or {}).get("buyer")] if role == "Sabhi party" else []):
            if str(n or "").strip():
                out.setdefault(_pkey(n), str(n).strip())
    return out

def rk_ledger():
    st.subheader("📗 Consignor / Consignee Ledger")
    role = st.radio("Kiska ledger?", ["Consignor", "Consignee", "Sabhi party"], horizontal=True, key="rkl_r")
    rows, ent, billed = _rk_book(); names = _rk_names(rows, role)
    if not names:
        st.info("Abhi koi party kisi saved LR mein nahi hai."); return
    if st.session_state.get("rkl_p") not in names:
        st.session_state["rkl_p"] = None
    pk = st.selectbox("Party chunein", sorted(names, key=lambda k: names[k].lower()), index=None, key="rkl_p", format_func=lambda k: names.get(k, ""), placeholder="Naam type karke dhoondhein")
    p = _rk_period("rkl_", "Financial year", True)
    if not pk or not p:
        return
    mine = [e for e in ent if _pkey(e["party"]) == pk]
    if st.checkbox("Jin LR ka bhada doosri party degi wo bhi dikhayein (rakam nahi judegi)", value=True, key="rkl_e"):
        for r in rows:
            b = billed.get(_norm_no(r["lr_no"])); who = b["party"] if b else _rk_payer(r)
            if _pkey(who) != pk and pk in (_pkey(r.get("consignor")), _pkey(r.get("consignee"))):
                mine.append({"date": _lr_date(r) or dt.date.today(), "o": 0, "no": f"LR {r['lr_no']}", "txt": f"{r.get('frm', '')} - {r.get('to', '')} | Bhada {who} dega", "dr": 0.0, "cr": 0.0})
    mine.sort(key=lambda e: (e["date"], e["o"], e["no"]))
    op = bal = round(sum(e["dr"] - e["cr"] for e in mine if e["date"] < p[0]), 2); T = [["", "", "Opening balance", None, None, op]] if p[0].year > 2000 else []
    for e in mine:
        if p[0] <= e["date"] <= p[1]:
            bal = round(bal + e["dr"] - e["cr"], 2); T.append([e["date"], e["no"], e["txt"], e["dr"] or None, e["cr"] or None, bal])
    dr, cr = (round(sum(x[i] or 0 for x in T), 2) for i in (3, 4))
    rk_show(f"Ledger - {names[pk]}", _rk_sub(p), [{"title": "", "sheet": "Ledger", "total": True, "nosum": ("Baaki Rs",), "heads": [("Date", 54, "d"), ("LR / Bill", 74, "t"), ("Vivran", 210, "t"), ("Rakam Rs (Dr)", 74, "r"), ("Mila Rs (Cr)", 74, "r"), ("Baaki Rs", 74, "r")], "rows": T}],
            (("Opening", op), ("Rakam", dr), ("Mila", cr), ("Lena baaki" if bal >= 0 else "Party ka jama", abs(bal))), "rkl")
    st.caption("Baaki mein minus (-) ka matlab party ka paisa jama hai. Bill bana ho to bill wali party ka naam aur bill ki rakam, warna To Pay LR consignee ka aur baaki LR consignor ka. Mila = LR ka advance aur Paid LR (baad mein aaya payment is software mein likha nahi jaata).")

def rk_due():
    st.subheader("👥 Party-wise baaki")
    _rows, ent, _b = _rk_book(); g = {}
    for e in ent:
        x = g.setdefault(_pkey(e["party"]), [e["party"] or "(naam nahi likha)", 0.0, 0.0]); x[1] += e["dr"]; x[2] += e["cr"]
    only = st.checkbox("Sirf jinse paisa baaki hai", value=True, key="rkd_o")
    T = sorted([[x[0], round(x[1], 2), round(x[2], 2), round(x[1] - x[2], 2)] for x in g.values() if not only or x[1] - x[2] > .5], key=lambda x: -x[3])
    rk_show("Party-wise baaki", f"{dt.date.today():%d-%m-%Y} tak", [{"title": "", "sheet": "Party baaki", "total": True, "heads": [("Party", 240, "t"), ("Kul rakam Rs", 95, "r"), ("Mil chuka Rs", 95, "r"), ("Baaki Rs", 95, "r")], "rows": T}], (("Party", str(len(T))), ("Kul baaki", round(sum(x[3] for x in T), 2))), "rkd")
    st.caption("Bill bana ho to bill wali party ka naam aur bill ki rakam, warna To Pay LR consignee ka aur baaki LR consignor ka. Mila = LR ka advance aur Paid LR (baad mein aaya payment is software mein likha nahi jaata).")

# ---------- Truck-wise ----------
def _rk_trucks(r):
    """{key: naam}"""
    return {re.sub(r"[^A-Z0-9]", "", str(x).upper()): str(x).strip().upper() for x in [r.get("truck")] if re.sub(r"[^A-Z0-9]", "", str(x).upper())}

def rk_truck():
    st.subheader("🚛 Truck-wise Report")
    p = _rk_period("rkt_")
    if not p:
        return
    rows = [r for r in lr_all() if _lr_date(r) and p[0] <= _lr_date(r) <= p[1]]; g, nm = {}, {}
    for r in rows:
        for k, n in (_rk_trucks(r) or {"": "(truck nahi likha)"}).items():
            nm.setdefault(k, n); g.setdefault(k, []).append(r)
    tk = st.selectbox("Truck", ["*"] + sorted(k for k in g if k), key="rkt_t", format_func=lambda k: "Sabhi truck" if k == "*" else nm.get(k, k))
    if tk != "*" and tk in g:
        L = g[tk]; t = rk_lr_table(L, "")
        rk_show(f"Truck Report - {nm[tk]}", _rk_sub(p), [t], (("LR", str(len(L))), ("Total", round(sum(map(_rk_tot, L)), 2)), ("LR par mila", round(sum(map(_rk_got, L)), 2)), ("Baaki", round(sum(_rk_tot(r) - _rk_got(r) for r in L), 2))), "rkt1"); return
    T = [[nm[k], len(v), _rk_pk_sum(v), ", ".join(dict.fromkeys(str(r.get("to") or "").strip() for r in v if r.get("to"))), max(map(_lr_date, v)), round(sum(map(_rk_tot, v)), 2), round(sum(map(_rk_got, v)), 2), round(sum(_rk_tot(r) - _rk_got(r) for r in v), 2)] for k, v in sorted(g.items(), key=lambda x: (x[0] == "", x[0]))]
    rk_show("Truck-wise Report", _rk_sub(p), [_rk_nb({"title": "", "sheet": "Truck-wise", "total": True, "heads": [("Truck", 84, "t"), ("LR", 34, "n"), ("Pkgs", 44, "n"), ("Kahan gaya", 170, "t"), ("Aakhri LR", 56, "d"), ("Total Rs", 74, "r"), ("Mila Rs", 74, "r"), ("Baaki Rs", 74, "r")], "rows": T})],
            (("Truck", str(len([k for k in g if k]))), ("LR", str(len(rows))), ("Total", round(sum(map(_rk_tot, rows)), 2))), "rkt")

def _rk_pk_sum(v):
    return round(sum(map(_rk_pk, v)), 2)

# ---------- Reports page ----------
def rep_center():
    R = {"📄 LR Report (day / month / LR list)": reports_page, "🧾 Invoice Report": rk_invoice, "🚛 Truck-wise Report": rk_truck, "📗 Consignor / Consignee Ledger": rk_ledger, "👥 Party-wise baaki": rk_due}
    w = st.selectbox("📑 Kaunsi report chahiye?", list(R), key="rk_which") if len(R) > 1 else list(R)[0]
    R[w]()

MENU = ["Naya LR", "Saved LR", "🚚 Truck Report", "🧾 Bill", "🗂️ Saved Bills", "🏢 Parties", "📒 LR Register", "📊 Reports", "Company Details", "🔐 Password"]
page = st.radio("Menu", MENU, horizontal=True, key="page", label_visibility="collapsed")
if page not in ("Naya LR", "🧾 Bill", "Company Details", "💾 Backup", "🔐 Password", "🚚 Challan", "Subscription"):   # list wale page chaude, taaki Edit / Delete dikhe
    st.markdown("<style>[data-testid='stMainBlockContainer'], .block-container {max-width: 1500px !important;}</style>", unsafe_allow_html=True)
if page != "📒 LR Register":
    st.session_state["rg_edit"] = None      # adhura badlav agli nayi entry par na lage
_del_msg()   # kisi bhi page par delete ka jawab

if page == "🔐 Password":
    st.subheader("Password badlein")
    with st.form("pw_change", clear_on_submit=True):
        old = st.text_input("Purana password", type="password")
        n1 = st.text_input("Naya password", type="password")
        n2 = st.text_input("Naya password dobara", type="password")
        if st.form_submit_button("💾 Password badlein", type="primary", **WIDE):
            try:
                if not pw_check(old, pw_get()):
                    st.error("Purana password galat hai.")
                elif len(n1) < 4:
                    st.error("Naya password kam se kam 4 akshar ka rakhein.")
                elif n1 != n2:
                    st.error("Naye dono password ek jaise nahi hain.")
                else:
                    pw_set(n1)
                    st.success("Password badal gaya. Agli baar naya password daalein.")
            except Exception as e:
                st.error(f"Password nahi badla: {e}")
    st.caption("Password bhool jaayein to Streamlit Secrets mein MASTER_PASSWORD = \"koi password\" daalkar usse khol sakte hain, phir yahan naya password rakh dein.")
    st.divider()
    if st.button("🚪 Logout", **WIDE):
        st.session_state["auth"] = False
        st.rerun()

if page == "🧾 Bill":
    bill_page()

if page == "🗂️ Saved Bills":
    saved_bills_page()

if page == "🚚 Truck Report":
    truck_page()

if page == "🏢 Parties":
    parties_page()

if page == "📒 LR Register":
    register_page()

if page == "📊 Reports":
    rep_center()


if page == "Naya LR":
    if st.session_state.get("edit_lr"):
        st.info(f"✏️ Edit mode: LR {st.session_state['edit_lr']} - badlav karke PDF download karein, LR apne aap update ho jaayega.")
    _g = st.session_state.get("audio_gen", 0)
    st.audio_input("🎤 Mic dabake bolein, phir rok dein", key=f"mic_{_g}")
    st.file_uploader("📁 Ya voice file upload karein (WhatsApp voice note, mp3, m4a, wav, ogg, opus)",
                     type=["wav", "mp3", "m4a", "aac", "ogg", "opus", "oga", "flac"], key=f"upl_{_g}")
    st.text_area("Ya yahan type karein / bola hua text edit karein", key="spoken", height=80)
    st.button("🤖 Form bharein", type="primary", **WIDE, on_click=do_fill)
    if "msg" in st.session_state:
        kind, txt = st.session_state.pop("msg")
        getattr(st, kind)(txt)

    st.subheader("LR Form")
    plist = parties()
    c1, c2, c3 = st.columns([1.2, 1, 1.5])
    c1.text_input("G.R. No. (LR No.)", key="f_lr_no")
    c2.date_input("Date", key="f_date", format="DD-MM-YYYY", on_change=_date_cb)
    c3.text_input("Booking No.", key="f_book_no")
    _no = _norm_no(st.session_state["f_lr_no"])
    if _no and _no in lr_numbers() and _norm_no(st.session_state.get("edit_lr")) != _no:
        st.warning(f"⚠️ LR {st.session_state['f_lr_no'].strip()} pehle se ban chuki hai! Naya LR number daalein, "
                   "ya purani LR badalni ho to 'Saved LR' se Edit karein.")
    for who, gk in (("consignor", "f_cnor_gst"), ("consignee", "f_cnee_gst")):
        _pn = party_names()
        st.selectbox(f"📋 Saved {who} chunein", list(_pn), index=None, key="pick_" + who, format_func=lambda k: _pn.get(k, k),
                     placeholder="Naam type karke dhoondhein, ya neeche naya naam likhein" if _pn else "Pehli LR save hote hi naam yahan aayenge",
                     on_change=_party_pick_cb, args=(who,))
        n1, n2 = st.columns([2, 1])
        n1.text_input(who.capitalize(), key="f_" + who, on_change=_party_gst_cb, args=(who,))
        n2.text_input(f"{who.capitalize()} GSTIN", key=gk, on_change=_gst_upper_cb, args=(gk,),
                      placeholder="ek baar daalne par yaad rahega")
        g = str(st.session_state.get(gk, "")).strip()
        if g and not GSTIN_RE.match(g):
            n2.caption("⚠️ GSTIN sahi nahi lag raha (15 akshar, jaise 08AAACI9363D1ZK)")
        st.text_input(f"{who.capitalize()} Address", key=f"f_{who}_addr", placeholder="ek baar daalne par yaad rahega")
    c1, c2 = st.columns(2)
    _pl = place_names()
    for col_, k, lab in ((c1, "frm", "From"), (c2, "to", "To")):
        col_.selectbox(f"📋 Saved {lab} chunein", _pl, index=None, key="pick_" + k,
                       placeholder="Jagah type karke dhoondhein" if _pl else "Pehli LR ke baad jagah yahan aayengi", on_change=_place_pick_cb, args=(k,))
        col_.text_input(lab, key="f_" + k, placeholder="PALI, RAJASTHAN - 306105" if k == "frm" else "DELHI, DELHI - 110042")
    _tn = truck_names()
    c1.selectbox("📋 Saved Truck chunein", _tn, index=None, key="pick_truck", placeholder="Truck number type karke dhoondhein" if _tn else "Pehli LR ke baad truck yahan aayenge",
                 on_change=_place_pick_cb, args=("truck",))
    c1.text_input("Truck No.", key="f_truck", placeholder="RJ14GL7466", on_change=_truck_up_cb)
    c2.text_input("Delivery at", key="f_delivery", placeholder=city_of(st.session_state["f_to"]) or "khaali = To wala shehar")
    st.markdown("**Items** (Packages · Method of Packing · Description · Weight sirf pehli line mein)")
    for i in range(int(st.session_state["n_items"])):
        if i:
            st.markdown(f"<div style='margin-top:4px;font-size:0.85em;opacity:.7'>Item {i + 1}</div>", unsafe_allow_html=True)
        if i == 0:
            a, b, w1, w2 = st.columns([1, 1.6, 1.5, 1.1])
        else:   # doosre item mein weight nahi - khaali jagah na bane
            a, b = st.columns([1, 1.6])
        a.text_input("Packages", key=f"f_ipk_{i}", placeholder="Pkgs")
        b.text_input("Method of Packing", key=f"f_ipack_{i}", placeholder="Packing")
        # Description: poori chaudai, 2 line ooncha - lamba description poora dikhe
        st.text_area("Description (said to contain)", key=f"f_idesc_{i}", height=72, placeholder="Description (lamba ho to bhi yahan poora likhein)")
        if i == 0:   # Actual / Charged weight sirf pehle item ke saath; 2nd, 3rd item mein khaali
            w1.text_input("Weight Actual", key="f_weight", placeholder="2 MT / 500 KG / Fixed", on_change=_lr_rate_cb,
                          help="Unit saath mein likhein: 2 MT, 500 KG ya Fixed. Sirf number likha to KG maana jaayega.")
            w2.text_input("Charged Wt", key="f_cweight", placeholder="khaali = Actual", on_change=_lr_rate_cb,
                          help="Alag ho to hi likhein, khaali chhoda to Actual weight hi chhapega.")
    i1, i2 = st.columns(2)
    i1.button("➕ Item jodein", **WIDE, on_click=add_item, disabled=st.session_state["n_items"] >= MAXI)
    i2.button("➖ Aakhri item hatayein", **WIDE, on_click=del_item, disabled=st.session_state["n_items"] <= 1)
    r1, r2, r3 = st.columns(3)
    r1.text_input("Rate Rs.", key="f_rate", on_change=_lr_rate_cb, placeholder="jaise 850",
                  help="Rate daalte hi Freight apne aap ban jaata hai (Charged Weight x Rate). Freight haath se bhi badal sakte hain. Ye rate bill mein bhi jaata hai.")
    r2.selectbox("Rate kis par", list(RATE_UNITS), key="f_runit", format_func=RATE_UNITS.get, on_change=_lr_rate_cb)
    if num(st.session_state.get("f_rate")):
        r3.caption(f"Freight = {st.session_state.get('f_cweight') or st.session_state.get('f_weight') or '?'} x Rs {st.session_state['f_rate']} {RATE_UNITS[st.session_state['f_runit']].lower()}")
    c1, c2, c3, c4 = st.columns(4)
    c1.text_input("Freight Rs.", key="f_freight"); c2.text_input("Additional Charges", key="f_addl")
    c3.text_input("Discount", key="f_discount"); c4.text_input("Advance Rs.", key="f_advance")
    c1, c2, c3 = st.columns([1.6, 1.3, 1.1])
    c1.radio("GST (RCM 5%) kaun bharega?", PAYERS, key="f_gst_by", horizontal=True)
    c2.selectbox("Freight type (chunein to hi LR par chhapega)", FTYPES, key="f_ftype", format_func=lambda x: x or "-")
    c3.text_input("Mode", key="f_mode")
    c1, c2 = st.columns(2)
    c1.text_input("Value", key="f_value")
    c2.text_input("Invoice Number (ek se zyada ho to comma se alag karein)", key="f_invoice")
    c1.text_input("PO Number", key="f_po", placeholder="Purchase Order no. (na ho to khaali)")
    with st.expander("🛡️ Insurance (maal ka bima ho to)"):
        c1, c2 = st.columns(2)
        c1.text_input("Policy No.", key="f_ins_policy"); c2.text_input("Policy Date", key="f_ins_date")
        c1.text_input("Policy Amount", key="f_ins_amount"); c2.text_input("Insurance Company", key="f_ins_company")
    tot = lr_total({k: st.session_state["f_" + k] for k in ("freight", "addl", "discount")})
    st.write(f"**Total: Rs {inr(tot)}  |  Grand Total / Balance: Rs {inr(tot - num(st.session_state['f_advance']))}**")

    st.session_state.setdefault("f_sign", True)
    c1, c2 = st.columns(2)
    c1.checkbox("✍️ Stamp + digital signature lagayein", key="f_sign")
    c2.checkbox('"DUPLICATE / REPRINT" chhapein', key="f_wmark")
    d = {k: st.session_state["f_" + k] for k in KEYS}
    d["items"] = get_items(st.session_state)
    d["packages"], d["packing"], d["descr"] = items_summary(d["items"])
    d["sign"] = st.session_state["f_sign"]
    d["weight"], d["wunit"] = parse_wt(st.session_state["f_weight"])
    d["cweight"], d["cunit"] = parse_wt(st.session_state["f_cweight"])
    if not d["cweight"]:
        d["cunit"] = d["wunit"]
    d["truck"] = truck_key(d["truck"]); d["gst_by"] = st.session_state["f_gst_by"]
    d["ftype"] = st.session_state["f_ftype"]; d["date"] = str(st.session_state["f_date"])
    d["consignor_gst"] = str(st.session_state["f_cnor_gst"]).strip().upper()
    d["consignee_gst"] = str(st.session_state["f_cnee_gst"]).strip().upper()
    d["po_no"] = str(st.session_state.get("f_po", "")).strip()
    d["rate"] = str(st.session_state.get("f_rate", "")).strip(); d["runit"] = st.session_state.get("f_runit", "MT")
    d["ver"] = lr_version(d)
    copy_choice("ncopy_new")
    b1, b2, b3 = st.columns(3)
    editing = st.session_state.get("edit_lr")
    sv = "💾 Update" if editing else "💾 Save"
    pdf = make_pdf(d, bool(st.session_state.get("f_wmark")))
    fname = pdf_name(d)
    wa_to = cfg("WA_TO")
    if wa_ready() and wa_number(wa_to):
        st.checkbox(f"📲 PDF download karte hi WhatsApp par {wa_number(wa_to)} ko bhejein", value=True, key="f_wa")
    send = wa_ready() and wa_number(wa_to) and st.session_state.get("f_wa", True)
    if send:
        summary = f"{d['lr_no']} | {d['frm']} se {d['to']} | {d['consignor']}"[:200]
        caption = f"LR No: {d['lr_no']}\n{d['frm']} to {d['to']}\nConsignor: {d['consignor']}\nConsignee: {d['consignee']}\nTruck: {d['truck']}\nGoods: {d['packages']} {d['packing']} {d['descr']}"
        b1.download_button(f"{sv} + 📄 PDF + WhatsApp", pdf, file_name=fname, mime="application/pdf", **WIDE,
                           type="primary", on_click=dl_cb, args=(d, pdf, fname, wa_to, caption, summary))
    else:
        b1.download_button(f"{sv} + 📄 PDF", pdf, file_name=fname, mime="application/pdf", **WIDE,
                           type="primary", on_click=dl_cb, args=(d,))
        if not wa_ready():
            st.caption("WhatsApp par apne aap bhejne ke liye secrets mein WA_TOKEN aur WA_PHONE_ID daalein.")
    try:
        b3.download_button("🔳 QR (PNG)", qr_png(lr_qr_payload(d)), file_name=re.sub(r"[^A-Za-z0-9-]+", "-", d['lr_no']) + "_QR.png", mime="image/png", **WIDE)
    except Exception as e:
        b3.caption(f"QR nahi bana: {e}")
    b2.button(f"{sv} + 🖨️ Print", **WIDE, on_click=save_print_cb, args=(d,))
    if st.session_state.pop("do_print_lr", False):
        st.caption("LR save ho gaya. Print window na khule (mobile par) to ye button dabayein:")
        print_button(pdf, "🖨️ LR Print karein", "plr", auto=True)
    if "msg2" in st.session_state:
        kind, txt = st.session_state.pop("msg2")
        getattr(st, kind)(txt)
    st.button("🧾 Is LR ka Bill banayein", **WIDE, on_click=bill_from_form_cb, args=(d,))
    st.button("➕ Naya LR (form saaf)", **WIDE, on_click=reset_form)

if page == "Saved LR":
    st.caption("Storage: " + storage_mode())
    try:
        rows = lr_all()
    except Exception as e:
        rows = []
        st.error(f"Saved LR nahi mil paye: {e}")
    if not rows:
        st.info("Abhi koi LR save nahi hua. PDF download karte hi LR apne aap save ho jaata hai.")
    else:
        q = st.text_input("🔎 Khojein (LR number, party, truck, city...)", key="lr_q").strip().lower()
        def _line(r):
            return " ".join(str(r.get(k, "")) for k in ("lr_no", "consignor", "consignee", "frm", "to", "truck", "invoice")).lower()
        shown = [r for r in rows if q in _line(r)] if q else rows
        def _dd(x):
            try:
                return dt.date.fromisoformat(str(x)).strftime("%d-%m-%Y")
            except ValueError:
                return str(x)
        df = pd.DataFrame([{"LR No": r["lr_no"], "Date": _dd(r["date"]), "Consignor": r["consignor"], "Consignee": r["consignee"],
                            "From": r["frm"], "To": r["to"], "Truck": r["truck"], "Weight": wtxt(r), "Freight": f"{lr_total(r):g}" if lr_total(r) else "",
                            "Advance": r["advance"], "Invoice": r["invoice"],
                            "Bill No": (r.get("bill") or r.get("billed_in") or {}).get("inv_no", "")} for r in shown])
        pick_table(df, [A_lr(r) for r in shown], "tb6")
        st.caption(CLICK)
        if shown:
            idx = st.selectbox("Edit karne ke liye LR chunein", range(len(shown)), key="lr_pick",
                               format_func=lambda i: f"{shown[i]['lr_no']} | {_dd(shown[i]['date'])} | {shown[i]['consignee']}")
            e1, e2 = st.columns(2)
            e1.button("✏️ Ye LR edit karein / PDF dobara banayein", type="primary", **WIDE,
                      on_click=edit_lr_cb, args=(shown[idx],))
            e2.button("🧾 Bill dekhein" if (shown[idx].get("bill") or shown[idx].get("billed_in")) else "🧾 Is LR ka Bill banayein", **WIDE,
                      on_click=open_bill_cb, args=(shown[idx]["lr_no"],))
            delete_ui("lr", shown[idx]["lr_no"], f"LR {shown[idx]['lr_no']}")
            copy_choice("ncopy_saved")
            st.checkbox('"DUPLICATE / REPRINT" chhapein', value=True, key="s_wmark")
            p1, p2 = st.columns(2)
            with p1:
                try:
                    _spdf = make_pdf(shown[idx], st.session_state.get("s_wmark", True))
                    st.download_button("📄 LR PDF download", _spdf, file_name=pdf_name(shown[idx]), mime="application/pdf", **WIDE)
                    print_button(_spdf, f"🖨️ LR {shown[idx]['lr_no']} Print", "slr")
                except Exception as e:
                    st.caption(f"LR print nahi bana: {e}")
            with p2:
                if shown[idx].get("bill"):
                    try:
                        print_button(make_bill_pdf(shown[idx], shown[idx]["bill"]), f"🖨️ Bill {shown[idx]['bill'].get('inv_no', '')} Print", "sbill")
                    except Exception as e:
                        st.caption(f"Bill print nahi bana: {e}")
        else:
            st.warning("Koi LR nahi mila.")
        st.download_button("⬇️ Excel/CSV", df.to_csv(index=False).encode("utf-8-sig"), "lr_list.csv", "text/csv")

if page == "Company Details":
    st.caption("Ye details LR ke PDF mein upar chhapti hain. Badalkar Save karein.")
    FIELDS = [("COMPANY_NAME", "Company ka naam", ""), ("TAGLINE", "Tagline (naam ke neeche wali line)", ""),
              ("COMPANY_ADDRESS", "Poora address", ""), ("GSTIN", "GSTIN", ""),
              ("MOBILES", "Mobile numbers (comma se alag, max 3)", ""), ("EMAIL", "Email (bill aur Excel par)", ""),
              ("LR_COPIES", "LR ki copies (comma se alag; har copy ka alag page)", "CONSIGNEE COPY,CONSIGNOR COPY,DRIVER COPY,TRANSPORTER COPY"),
              ("APP_URL", "App ka online link (QR scan par LR isi se khulega, jaise https://xxxx.streamlit.app)", ""), ("LR_QR", "Online LR par 'Scan to open LR' QR (YES / NO)", ""),
              ("LR_PREFIX", "G.R. number ka prefix ({FY} = financial year, jaise 2026-27)", ""), ("LR_START", "Pehla G.R. number (is software se, jaise 2)", ""),
              ("BOOK_PREFIX", "Booking number ka prefix", ""),
              ("WA_TO", "WhatsApp number jis par LR PDF jaana hai (country code ke saath)", ""),
              ("BILL_PREFIX", "Bill number ka prefix ({FY} = financial year)", ""),
              ("BILL_START", "Pehla bill number (is software se banne wala, jaise 25)", "1"),
              ("BILL_COPIES", "Bill ki copies (comma se alag, jaise ORIGINAL FOR RECIPIENT,DUPLICATE FOR TRANSPORTER)", "ORIGINAL FOR RECIPIENT"),
              ] + BANK_FIELDS
    with st.form("company"):
        vals = {k: st.text_input(lab, value=cfg(k, dflt), key="cfg_" + k) for k, lab, dflt in FIELDS}
        logo = st.file_uploader("Logo (png/jpg) - company ke naam ke saath lagega", type=["png", "jpg", "jpeg"])
        stamp_up = st.file_uploader("Rubber stamp (png/jpg) - LR aur bill par sign ke saath", type=["png", "jpg", "jpeg"])
        sign_up = st.file_uploader("Digital signature (png/jpg) - LR aur bill par", type=["png", "jpg", "jpeg"])
        upi_up = st.file_uploader("UPI / PhonePe QR (png/jpg) - LR aur bill par Scan & Pay", type=["png", "jpg", "jpeg"])
        if st.form_submit_button("💾 Save Company Details", **WIDE):
            try:
                cfg_save({k: v.strip() for k, v in vals.items()})
                if upi_up is not None:
                    from PIL import Image
                    Image.open(io.BytesIO(upi_up.getvalue())).convert("RGB").save(UPI)
                if logo is not None:
                    open(LOGO, "wb").write(prep_png(logo.getvalue(), max_w=420))
                if stamp_up is not None:
                    open(STAMP, "wb").write(prep_png(stamp_up.getvalue(), max_w=900))
                if sign_up is not None:
                    open(SIGN, "wb").write(prep_png(sign_up.getvalue(), ink=(20, 50, 200), max_w=700))
            except Exception as e:
                st.error(f"Save nahi hua: {e}")
            else:
                st.success("Save ho gaya. Ab se PDF mein ye details aayengi.")
    cc1, cc2 = st.columns(2)
    if os.path.exists(LOGO):
        cc1.image(LOGO, width=90, caption="Current logo")
    if os.path.exists(SIGN):
        cc2.image(SIGN, width=140, caption="Current signature")
    if os.path.exists(STAMP):
        cc1.image(STAMP, width=110, caption="Current rubber stamp")
    if os.path.exists(UPI):
        cc2.image(UPI, width=140, caption="Current UPI QR")
