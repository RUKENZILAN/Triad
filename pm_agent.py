"""AJAN 2 — PRD yazarı. Onaylanan tek tema + ürün bağlamı → yapılandırılmış PRD."""
import glob, json, config, llm, mocks

def load_context():
    parts = [f"### {f}\n{open(f, encoding='utf-8').read()}" for f in sorted(glob.glob("context/*.md"))]
    return "\n\n".join(parts)[:config.CONTEXT_CHAR_LIMIT]

SYS = """Sen kıdemli bir Ürün Yöneticisisin. Verilen sorun, kanıtlar ve ürün bağlamıyla PRD yaz.
Kurallar: bağlamdaki mimari/kararlarla ÇELİŞME; bilmediğin şeyi uydurma, open_questions'a yaz;
her kabul kriteri Given/When/Then ve ÖLÇÜLEBİLİR olsun; 'hızlı','kolay','sezgisel' gibi belirsiz kelime yasak.
Revizyon modunda: verilen eleştiri bulgularının HEPSİNİ gider, gereksiz yeniden yazma.
Şema: {"title","problem","goals":[],"non_goals":[],"user_stories":[{"as","want","so_that","acceptance_criteria":[]}],
"requirements":[],"dependencies":[],"risks":[],"edge_cases":[],"success_metrics":[],"open_questions":[]}"""

LIST_FIELDS = ("goals", "non_goals", "user_stories", "requirements", "dependencies",
               "risks", "edge_cases", "success_metrics", "open_questions")

def _validate_prd(prd):
    if not isinstance(prd, dict):
        raise ValueError("PM response must be a PRD object.")
    for field in ("title", "problem"):
        if not isinstance(prd.get(field), str) or not prd[field].strip():
            raise ValueError(f"PM response is missing a valid {field}.")
    for field in LIST_FIELDS:
        if not isinstance(prd.get(field), list):
            raise ValueError(f"PM response field {field} must be a list.")
    for i, story in enumerate(prd["user_stories"]):
        if not isinstance(story, dict):
            raise ValueError(f"PM user story {i} must be an object.")
        for field in ("as", "want", "so_that"):
            if not isinstance(story.get(field), str) or not story[field].strip():
                raise ValueError(f"PM user story {i} is missing a valid {field}.")
        criteria = story.get("acceptance_criteria")
        if not isinstance(criteria, list) or not all(
            isinstance(criterion, str) and criterion.strip() for criterion in criteria
        ):
            raise ValueError(f"PM user story {i} acceptance_criteria must be a list of non-empty strings.")
    for field in LIST_FIELDS:
        if field == "user_stories":
            continue
        if not all(isinstance(item, str) and item.strip() for item in prd[field]):
            raise ValueError(f"PM response field {field} must contain non-empty strings.")
    return prd

def write(theme, evidence, prior=None, issues=None):
    if llm.MOCK:
        result = mocks.pm(theme, issues)
    else:
        user = dict(sorun=theme, kanitlar=evidence, baglam=load_context())
        if prior: user.update(onceki_prd=prior, eleştiri_bulguları=issues)
        result = llm.call_json(SYS, json.dumps(user, ensure_ascii=False), max_tokens=6000, role="pm")
    return _validate_prd(result)

def render(p):
    L = lambda xs: "\n".join(f"- {x}" for x in xs) or "- (yok)"
    md = [f"# PRD: {p['title']}", "## Problem", p["problem"], "## Hedefler", L(p["goals"]), "## Hedef Dışı", L(p["non_goals"]), "## Kullanıcı Hikayeleri"]
    for i, s in enumerate(p["user_stories"], 1):
        md += [f"**US-{i}:** {s['as']} olarak, {s['want']} istiyorum; böylece {s['so_that']}.", "Kabul kriterleri:", L(s["acceptance_criteria"])]
    for h, k in [("Gereksinimler", "requirements"), ("Bağımlılıklar", "dependencies"), ("Riskler", "risks"),
                 ("Uç Durumlar", "edge_cases"), ("Başarı Metrikleri", "success_metrics"), ("Açık Sorular", "open_questions")]:
        md += [f"## {h}", L(p.get(k, []))]
    return "\n\n".join(md)
