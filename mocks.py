"""LLM_MODE=mock için çevrimdışı test yanıtları (API anahtarı gerektirmez)."""
import json
RULES = [("export_csv", "CSV dışa aktarma bozuk", ["export", "csv", "dışa"]),
         ("login_failures", "Giriş/oturum hataları", ["login", "sign in", "giriş", "password", "şifre"]),
         ("slow_dashboard", "Dashboard yavaş yükleniyor", ["slow", "lag", "yavaş", "loading"])]
def tag(items):
    out = []
    for i in items:
        t = i["text"].lower()
        k = next(((k, ti) for k, ti, kw in RULES if any(w in t for w in kw)), None)
        out.append(dict(id=i["id"], theme_key=k[0] if k else "uncategorized", theme_title=k[1] if k else "Diğer",
                        root_cause="(mock) kök neden hipotezi"))
    return {"items": out}
def report(top):
    return {"summary": "(mock) Bu hafta öne çıkan 3 sorun.",
            "items": [dict(theme_key=t["theme_key"], insight="(mock) içgörü", recommended_next_step="(mock) sonraki adım") for t in top]}
def pm(theme, issues):
    prd = {"title": f"{theme['title']} İyileştirmesi", "problem": "Kullanıcılar bu akışta sürekli hata yaşıyor.",
           "goals": ["Şikayet hacmini düşürmek", "Akışı hızlı hale getirmek"], "non_goals": ["Tam yeniden tasarım"],
           "user_stories": [{"as": "bir yönetici", "want": "raporu sorunsuz indirmek", "so_that": "toplantıya hazırlanayım",
                             "acceptance_criteria": ["Given geçerli oturum, When indir'e basılır, Then dosya 10 sn içinde iner"]}],
           "requirements": ["Mevcut export servisi yeniden kullanılacak"], "dependencies": [], "risks": [],
           "edge_cases": [], "success_metrics": ["Konuyla ilgili bilet sayısı"], "open_questions": []}
    if issues:  # revizyon: eleştirmenin bulgularını gider
        prd["goals"][1] = "P95 yanıt süresini 3 sn altına indirmek"
        prd["edge_cases"] = ["Boş veri seti", "10 milyon+ satır", "Oturum export sırasında sona ererse"]
        prd["dependencies"] = ["Export servisi (architecture.md §2) — kuyruk kapasitesi"]
    return prd
def review(prd):
    s = json.dumps(prd, ensure_ascii=False).lower(); issues = []
    if not prd.get("edge_cases"): issues.append(dict(severity="major", category="edge_case", location="edge_cases", problem="Uç durumlar boş.", suggestion="Boş veri, büyük veri, oturum bitişi ekle."))
    if "hızlı" in s: issues.append(dict(severity="major", category="ambiguity", location="goals[1]", problem="'hızlı' ölçülemez.", suggestion="Sayısal hedef ver."))
    if not prd.get("dependencies"): issues.append(dict(severity="minor", category="dependency", location="dependencies", problem="Bağımlılık yok.", suggestion="Context'teki servisleri kontrol et."))
    return {"score": 9 - 2 * len(issues), "issues": issues}
