"""AJAN 1 — Sentez & Kümeleme. LLM yalnızca etiketler/yorumlar; SAYILARI KOD HESAPLAR."""
import re, json, datetime as dt, collections
import config, db, llm, mocks

TAG_SYS = """Sen bir ürün araştırmacısısın. Her geri bildirimi bir 'tema'ya ata.
Mevcut temalardan biri uyuyorsa AYNEN onun theme_key'ini kullan; yoksa yeni üret (snake_case, a-z0-9_, 3-40 karakter).
Kök nedeni (root_cause) tek cümleyle yaz; belirtiye değil nedene odaklan.
Şema: {"items":[{"id":int,"theme_key":str,"theme_title":str,"root_cause":str}]}"""

def tag_new(c):
    rows = c.execute("SELECT id,text FROM feedback WHERE theme_key IS NULL").fetchall()
    for i in range(0, len(rows), config.BATCH_SIZE):
        batch = [dict(r) for r in rows[i:i + config.BATCH_SIZE]]
        ids = {b["id"] for b in batch}
        known = [dict(r) for r in c.execute("SELECT theme_key,title FROM themes")]
        res = mocks.tag(batch) if llm.MOCK else llm.call_json(
            TAG_SYS, json.dumps({"mevcut_temalar": known, "kayitlar": batch}, ensure_ascii=False), role="researcher")
        for it in res.get("items", []):
            if it.get("id") not in ids: continue                       # halüsine ID'yi reddet
            k = it.get("theme_key", "")
            if not re.fullmatch(r"[a-z0-9_]{3,40}", k): k = "uncategorized"
            c.execute("INSERT OR IGNORE INTO themes VALUES(?,?,?)", (k, it.get("theme_title", k), it.get("root_cause", "")))
            c.execute("UPDATE feedback SET theme_key=? WHERE id=?", (k, it["id"]))
    c.commit()

def score(c, days=None):
    """Deterministik etki puanı = Σ segment_ağırlığı × (1 + min(ARR,100k)/10k)"""
    cutoff = (dt.datetime.utcnow() - dt.timedelta(days=days or config.WINDOW_DAYS)).isoformat()
    agg = collections.defaultdict(lambda: dict(count=0, impact=0.0, segments=collections.Counter(), sources=collections.Counter()))
    for r in c.execute("SELECT theme_key,segment,arr,source FROM feedback WHERE created_at>=? AND theme_key IS NOT NULL AND theme_key!='uncategorized'", (cutoff,)):
        a = agg[r["theme_key"]]; a["count"] += 1
        a["impact"] += config.SEGMENT_WEIGHTS.get(r["segment"], 1.0) * (1 + min(r["arr"], 100000) / 10000)
        a["segments"][r["segment"]] += 1; a["sources"][r["source"]] += 1
    out = []
    for k, a in agg.items():
        t = c.execute("SELECT title,root_cause FROM themes WHERE theme_key=?", (k,)).fetchone()
        out.append(dict(theme_key=k, title=t["title"], root_cause=t["root_cause"], count=a["count"],
                        impact=round(a["impact"], 1), segments=dict(a["segments"]), sources=dict(a["sources"])))
    return sorted(out, key=lambda x: -x["impact"])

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
