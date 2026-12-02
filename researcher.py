"""AJAN 1 — Sentez & Kümeleme. LLM yalnızca etiketler/yorumlar; SAYILARI KOD HESAPLAR."""
import re, json, datetime as dt, collections
import config, db, llm, mocks

TAG_SYS = """Sen bir ürün araştırmacısısın. Her geri bildirimi bir 'tema'ya ata.
Mevcut temalardan biri uyuyorsa AYNEN onun theme_key'ini kullan; yoksa yeni üret (snake_case, a-z0-9_, 3-40 karakter).
Kök nedeni (root_cause) tek cümleyle yaz; belirtiye değil nedene odaklan.
Şema: {"items":[{"id":int,"theme_key":str,"theme_title":str,"root_cause":str}]}"""

def _validate_tag_response(res, expected_ids):
    if not isinstance(res, dict) or not isinstance(res.get("items"), list):
        raise ValueError("Researcher tagging response must contain an items list.")
    received_ids = set()
    for i, item in enumerate(res["items"]):
        if not isinstance(item, dict):
            raise ValueError(f"Researcher tag item {i} must be an object.")
        if not isinstance(item.get("id"), int) or isinstance(item["id"], bool):
            raise ValueError(f"Researcher tag item {i} must have an integer id.")
        if item["id"] in expected_ids:
            if item["id"] in received_ids:
                raise ValueError(f"Researcher tagging response duplicates id {item['id']}.")
            received_ids.add(item["id"])
        for field in ("theme_key", "theme_title", "root_cause"):
            if not isinstance(item.get(field), str) or not item[field].strip():
                raise ValueError(f"Researcher tag item {i} is missing a valid {field}.")
    missing_ids = expected_ids - received_ids
    if missing_ids:
        raise ValueError(f"Researcher tagging response is missing ids: {', '.join(map(str, sorted(missing_ids)))}.")
    return res

def _validate_report_response(res, theme_keys):
    if not isinstance(res, dict) or not isinstance(res.get("summary"), str) or not res["summary"].strip() or not isinstance(res.get("items"), list):
        raise ValueError("Researcher report response must contain a summary and items list.")
    received = set()
    for i, item in enumerate(res["items"]):
        if not isinstance(item, dict):
            raise ValueError(f"Researcher report item {i} must be an object.")
        key = item.get("theme_key")
        if not isinstance(key, str) or key not in theme_keys:
            raise ValueError(f"Researcher report item {i} has an unknown theme_key.")
        for field in ("insight", "recommended_next_step"):
            if not isinstance(item.get(field), str) or not item[field].strip():
                raise ValueError(f"Researcher report item {i} is missing a valid {field}.")
        if key in received:
            raise ValueError(f"Researcher report contains duplicate theme_key {key!r}.")
        received.add(key)
    if received != set(theme_keys):
        raise ValueError("Researcher report is missing one or more requested themes.")
    return res

def tag_new(c):
    rows = c.execute("SELECT id,text FROM feedback WHERE theme_key IS NULL").fetchall()
    for i in range(0, len(rows), config.BATCH_SIZE):
        batch = [dict(r) for r in rows[i:i + config.BATCH_SIZE]]
        ids = {b["id"] for b in batch}
        known = [dict(r) for r in c.execute("SELECT theme_key,title FROM themes")]
        res = mocks.tag(batch) if llm.MOCK else llm.call_json(
            TAG_SYS, json.dumps({"mevcut_temalar": known, "kayitlar": batch}, ensure_ascii=False), role="researcher")
        res = _validate_tag_response(res, ids)
        for it in res.get("items", []):
            if it.get("id") not in ids: continue                       # halüsine ID'yi reddet
            k = it.get("theme_key", "")
            if not re.fullmatch(r"[a-z0-9_]{3,40}", k): k = "uncategorized"
            c.execute("INSERT OR IGNORE INTO themes VALUES(?,?,?)", (k, it.get("theme_title", k), it.get("root_cause", "")))
            c.execute("UPDATE feedback SET theme_key=? WHERE id=?", (k, it["id"]))
    c.commit()

def score(c, days=None):
    """Count account ARR once per theme; keep feedback volume as a separate signal."""
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=config.WINDOW_DAYS if days is None else days)).isoformat()
    rows = c.execute("SELECT theme_key,segment,arr,source,account_key FROM feedback WHERE julianday(created_at)>=julianday(?) AND theme_key IS NOT NULL AND theme_key!='uncategorized'", (cutoff,)).fetchall()
    agg = collections.defaultdict(lambda: {"count": 0, "accounts": {}, "unknown_arr": 0.0, "segments": collections.Counter(), "sources": collections.Counter()})
    for r in rows:
        x = agg[r["theme_key"]]; x["count"] += 1
        x["segments"][r["segment"]] += 1; x["sources"][r["source"]] += 1
        weight = config.SEGMENT_WEIGHTS.get(r["segment"], 1.0)
        arr = max(0.0, min(float(r["arr"] or 0), config.ARR_CAP))
        account = r["account_key"] if "account_key" in r.keys() else None
        if account:
            old = x["accounts"].get(account)
            if old is None or arr > old[0]: x["accounts"][account] = (arr, weight)
        else:
            # No stable account ID: use max exposure, never sum potentially duplicated tickets.
            x["unknown_arr"] = max(x["unknown_arr"], weight * (1 + arr / config.ARR_UNIT))
    out = []
    for key, x in agg.items():
        t = c.execute("SELECT title,root_cause FROM themes WHERE theme_key=?", (key,)).fetchone()
        impact = sum(w * (1 + arr / config.ARR_UNIT) for arr, w in x["accounts"].values()) + x["unknown_arr"]
        out.append(dict(theme_key=key,title=t["title"],root_cause=t["root_cause"],count=x["count"],
                        unique_accounts=len(x["accounts"]),impact=round(impact,1),
                        segments=dict(x["segments"]),sources=dict(x["sources"])))
    return sorted(out,key=lambda x:(-x["impact"],-x["count"],x["theme_key"]))

def evidence(c, theme_key, n=5):
    return [dict(r) for r in c.execute(
        "SELECT id,source,segment,arr,text FROM feedback WHERE theme_key=? ORDER BY arr DESC, created_at DESC LIMIT ?", (theme_key, n))]

REPORT_SYS = """Ürün yöneticisine haftalık rapor yaz. Sana verilen sayılar KESİNDİR; değiştirme, yeni sayı üretme.
Her tema için: kısa içgörü + önerilen sonraki adım.
Şema: {"summary":str,"items":[{"theme_key":str,"insight":str,"recommended_next_step":str}]}"""

def weekly_report(c):
    tag_new(c)
    top = score(c)[:3]
    if not top: return "# Haftalık rapor\n\nPencerede etiketlenmiş veri yok.\n"
    payload = [dict(t, evidence=evidence(c, t["theme_key"], 3)) for t in top]
    res = mocks.report(top) if llm.MOCK else llm.call_json(REPORT_SYS, json.dumps(payload, ensure_ascii=False), role="researcher")
    res = _validate_report_response(res, {t["theme_key"] for t in top})
    notes = {i["theme_key"]: i for i in res.get("items", [])}
    md = [f"# Haftalık En Kritik 3 Sorun — {dt.date.today()}\n", res.get("summary", ""), ""]
    for n, t in enumerate(top, 1):
        x = notes.get(t["theme_key"], {})
        md += [f"## {n}. {t['title']}  (`{t['theme_key']}`)",
               f"- **Etki puanı:** {t['impact']} · **Kayıt:** {t['count']} · **Segmentler:** {t['segments']} · **Kaynaklar:** {t['sources']}",
               f"- **Kök neden:** {t['root_cause']}", f"- **İçgörü:** {x.get('insight','-')}",
               f"- **Önerilen adım:** {x.get('recommended_next_step','-')}", "- **Kanıt:**"]
        md += [f"  - [{e['id']}] ({e['segment']}) {e['text'][:160]}" for e in evidence(c, t["theme_key"], 3)]
        md.append("")
    md.append(f"> Onay için: `python pipeline.py spec --theme <theme_key>`")
    return "\n".join(md)
