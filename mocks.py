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
    return {"title": f"{theme['title']} İyileştirmesi",
      "problem": "CSV dışa aktarma bazı raporlarda bozuk veya boş dosya üretiyor.",
      "goals": ["CSV dışa aktarma hatalarını 30 gün içinde başlangıç seviyesine göre %50 azaltmak"],
      "non_goals": ["Raporlama deneyimini baştan tasarlamak"],
      "user_stories": [{"as":"bir yönetici","want":"raporu CSV olarak indirmek","so_that":"verileri toplantıda kullanabileyim",
        "acceptance_criteria":["Given 100.000 satırdan küçük geçerli bir rapor, When kullanıcı CSV dışa aktarmayı başlatır, Then dosya 10 saniye içinde indirilebilir ve tüm satırları içerir.",
        "Given dışa aktarma sürerken oturum süresi dolarsa, When iş tamamlanır, Then kullanıcı yeniden kimlik doğrulaması yapmadan dosyaya erişemez."]}],
      "requirements":["CSV çıktısı UTF-8 kodlamalı olmalı","Uzun işlemler mevcut asenkron kuyruk üzerinden çalışmalı"],
      "dependencies":["Export servisi","SQS kuyruğu","S3 dosya depolama","OAuth2 kimlik doğrulaması"],
      "risks":["Büyük raporlar kuyruk kapasitesini aşabilir"],
      "edge_cases":["Boş veri seti","100.000 satırı aşan rapor","Oturumun işlem sırasında sona ermesi"],
      "success_metrics":["Baseline: son 30 gündeki CSV dışa aktarma hata sayısı; target: sonraki 30 günde %50 azalma; source: destek kayıtları ve export telemetrisi"],
      "open_questions":["100.000 satır üzerindeki raporlar için ürün davranışı onaylanmalı"]}

def review(prd):
    s = json.dumps(prd, ensure_ascii=False).lower(); issues = []
    if not prd.get("edge_cases"): issues.append(dict(issue_id="LLM.EDGE_CASES_EMPTY", severity="major", category="edge_case", location="edge_cases", problem="Uç durumlar boş.", suggestion="Boş veri, büyük veri, oturum bitişi ekle."))
    if "hızlı" in s: issues.append(dict(issue_id="LLM.AMBIGUOUS_GOAL", severity="major", category="ambiguity", location="goals[1]", problem="'hızlı' ölçülemez.", suggestion="Sayısal hedef ver."))
    if not prd.get("dependencies"): issues.append(dict(issue_id="LLM.DEPENDENCIES_EMPTY", severity="minor", category="dependency", location="dependencies", problem="Bağımlılık yok.", suggestion="Context'teki servisleri kontrol et."))
    return {"score": 9 - 2 * len(issues), "issues": issues}
