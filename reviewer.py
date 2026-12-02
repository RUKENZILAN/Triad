"""AJAN 3 — Eleştirmen. LLM bulguları üretir; GEÇ/KAL kararını KOD verir."""
import json, llm, mocks, pm_agent

SYS = """Sen acımasız bir QA/Reviewer'sın. PRD'yi şu açılardan denetle:
1) edge_case: eksik uç durum  2) dependency: bağlamdaki sistemlerle teknik bağımlılık/çelişki
3) ambiguity: ölçülemez/belirsiz ifade  4) testability: test edilemeyen kabul kriteri  5) completeness: şemada boş/zayıf bölüm
Her bulgu: severity (blocker|major|minor), category, location (alan adı/indeks), problem, suggestion.
Bulgu uydurma; yoksa boş liste döndür. Şema: {"score":0-10,"issues":[...]}"""

def review(prd):
    res = mocks.review(prd) if llm.MOCK else llm.call_json(SYS, json.dumps(dict(prd=prd, baglam=pm_agent.load_context()), ensure_ascii=False), role="reviewer")
    issues = [i for i in res.get("issues", []) if i.get("severity") in ("blocker", "major", "minor")]
    return dict(score=res.get("score"), issues=issues,
                passed=not any(i["severity"] in ("blocker", "major") for i in issues))   # deterministik kapı
