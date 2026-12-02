"""Orkestratör — sabit akış, LLM akış kararı vermez."""
import sys, argparse, json, datetime as dt, config, db, ingest, researcher, pm_agent, reviewer, publish

def cmd_report():
    c = db.conn(); md = researcher.weekly_report(c)
    p = f"reports/{dt.date.today().isocalendar()[0]}-W{dt.date.today().isocalendar()[1]:02d}.md"
    open(p, "w", encoding="utf-8").write(md); print(md); print(f"\n[kaydedildi] {p}")

def cmd_ingest(sources=None, days=1):
    result = ingest.run(sources, days)
    if not result["complete"]:
        sys.exit(1)
    return result

def cmd_spec(theme_key, targets=None, force=False):
    c = db.conn(); researcher.tag_new(c)
    t = next((x for x in researcher.score(c) if x["theme_key"] == theme_key), None)
    if not t: sys.exit(f"Tema bulunamadı: {theme_key}. Önce `report` çalıştırın.")
    ev = researcher.evidence(c, theme_key, 8)
    prd, log = pm_agent.write(t, ev), []
    for rnd in range(config.MAX_REVISIONS + 1):
        rev = reviewer.review(prd); log.append(dict(round=rnd, **rev))
        print(f"[review {rnd}] geçti={rev['passed']} bulgu={len(rev['issues'])} skor={rev['score']}")
        if rev["passed"] or rnd == config.MAX_REVISIONS: break
        prd = pm_agent.write(t, ev, prior=prd, issues=rev["issues"])
    status = "ONAYA HAZIR" if log[-1]["passed"] else "⚠ İNSAN İNCELEMESİ GEREKLİ (revizyon limiti doldu)"
    md = f"> **Durum:** {status} · {len(log)} review turu\n\n" + pm_agent.render(prd)
    md += "\n\n---\n## Review Günlüğü\n" + "\n".join(
        f"- Tur {l['round']}: {'GEÇTİ' if l['passed'] else 'KALDI'}; " + "; ".join(f"[{i['severity']}] {i['location']}: {i['problem']}" for i in l["issues"]) for l in log)
    p = f"specs/{theme_key}_{dt.date.today()}.md"; open(p, "w", encoding="utf-8").write(md); print(f"[kaydedildi] {p}")
    if targets: publish.run(p, md, log[-1]["passed"], targets, force)

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["ingest", "report", "spec"])
    ap.add_argument("--theme"); ap.add_argument("--publish", nargs="+", choices=["notion", "linear"]); ap.add_argument("--force", action="store_true"); ap.add_argument("--sources", nargs="*"); ap.add_argument("--days", type=int, default=1)
    a = ap.parse_args()
    if a.cmd == "ingest": cmd_ingest(a.sources, a.days)
    elif a.cmd == "report": cmd_report()
    else: cmd_spec(a.theme or sys.exit("--theme gerekli (insan onay kapısı)"), a.publish, a.force)
