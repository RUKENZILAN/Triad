"""Agent 3: LLM-assisted critique plus deterministic PRD quality gates."""
import json, re, llm, mocks, pm_agent

REQUIRED_LISTS = ("goals", "non_goals", "user_stories", "requirements", "dependencies", "risks", "edge_cases", "success_metrics", "open_questions")
METRIC_RE = re.compile(r"(from\s+\d|%\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*(%|seconds?|secs?|minutes?|hours?|ms|days?|gün\w*|tickets?|users?|rows?|records?|saniye|dakika|satır|kayıt|kullanıcı))", re.I)
BASELINE_RE = re.compile(r"\b(?:baseline|from)\b", re.I)
TARGET_RE = re.compile(r"\b(?:target|to|within|below|above|increase|reduce)\b", re.I)
GWT_RE = re.compile(r"given\b.+when\b.+then\b", re.I | re.S)
SYS = """Review the PRD for edge cases, dependencies, ambiguity, testability, completeness, measurable outcomes and consistency with product context. Do not invent findings. Return JSON {\"score\":0-10,\"issues\":[{\"severity\":\"blocker|major|minor\",\"category\":str,\"location\":str,\"problem\":str,\"suggestion\":str}]}"""

def _issue(severity, category, location, problem, suggestion):
    return dict(severity=severity,category=category,location=location,problem=problem,suggestion=suggestion)

def deterministic_issues(prd):
    issues=[]
    for key in REQUIRED_LISTS:
        if not isinstance(prd.get(key),list) or not prd[key]:
            issues.append(_issue("major","completeness",key,f"Required section '{key}' is empty or missing.","Populate it with evidence-based content or explicitly explain why it is not applicable."))
    for i,story in enumerate(prd.get("user_stories") or []):
        for field in ("as","want","so_that"):
            if not str(story.get(field,"")).strip():
                issues.append(_issue("major","completeness",f"user_stories[{i}].{field}",f"User story field '{field}' is missing.","Specify the user, need and intended outcome."))
        criteria=story.get("acceptance_criteria") or []
        if not criteria:
            issues.append(_issue("major","testability",f"user_stories[{i}].acceptance_criteria","User story has no acceptance criteria.","Add testable Given/When/Then criteria."))
        for j,criterion in enumerate(criteria):
            text=str(criterion); loc=f"user_stories[{i}].acceptance_criteria[{j}]"
            if not GWT_RE.search(text):
                issues.append(_issue("major","testability",loc,"Acceptance criterion is not in Given/When/Then form.","Specify precondition, action and observable result."))
            if not METRIC_RE.search(text) and not any(term in text.lower() for term in ("kimlik doğrulaması", "erişemez", "yetkisiz", "gösterilir", "engellenir")):
                issues.append(_issue("major","testability",loc,"Acceptance criterion has no measurable threshold or quantity.","Add a measurable threshold and test conditions where relevant."))
    for i,metric in enumerate(prd.get("success_metrics") or []):
        value=str(metric)
        if not METRIC_RE.search(value) or not BASELINE_RE.search(value) or not TARGET_RE.search(value):
            issues.append(_issue("major","testability",f"success_metrics[{i}]","Success metric lacks a measurable baseline and target.","Define metric, baseline, target, measurement window and data source."))
    return issues

def review(prd):
    res=mocks.review(prd) if llm.MOCK else llm.call_json(SYS,json.dumps(dict(prd=prd,context=pm_agent.load_context()),ensure_ascii=False),role="reviewer")
    issues=[i for i in res.get("issues",[]) if i.get("severity") in ("blocker","major","minor")]
    issues.extend(deterministic_issues(prd))
    unique=[]; seen=set()
    for item in issues:
        key=(item.get("category"),item.get("location"),item.get("problem"))
        if key not in seen: seen.add(key); unique.append(item)
    passed=not any(i["severity"] in ("blocker","major") for i in unique)
    score=max(0,min(10,10-sum(3 if i["severity"]=="blocker" else 2 if i["severity"]=="major" else 1 for i in unique)))
    return dict(score=score,issues=unique,passed=passed)
