"""Agent 3: LLM-assisted critique plus deterministic PRD quality gates."""
import json, re, llm, mocks, pm_agent

REQUIRED_LISTS = ("goals", "non_goals", "user_stories", "requirements", "dependencies", "risks", "edge_cases", "success_metrics", "open_questions")
METRIC_RE = re.compile(r"(from\s+\d|%\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*(%|seconds?|secs?|minutes?|hours?|ms|days?|gün\w*|tickets?|users?|rows?|records?|saniye|dakika|satır|kayıt|kullanıcı))", re.I)
BASELINE_RE = re.compile(r"\b(?:baseline|from)\b", re.I)
TARGET_RE = re.compile(r"\b(?:target|to|within|below|above|increase|reduce)\b", re.I)
GWT_RE = re.compile(r"given\b.+when\b.+then\b", re.I | re.S)
SEVERITY_RANK = {"minor": 1, "major": 2, "blocker": 3}
SYS = """Review the PRD for edge cases, dependencies, ambiguity, testability, completeness, measurable outcomes and consistency with product context. Do not invent findings. Return JSON {\"score\":0-10,\"issues\":[{\"issue_id\":str,\"severity\":\"blocker|major|minor\",\"category\":str,\"location\":str,\"problem\":str,\"suggestion\":str}]}.
Use the exact issue_id of a supplied deterministic finding when discussing that same rule at that location. Give each other finding its own stable issue_id; do not reuse IDs for different findings."""

def _issue(rule_id, severity, category, location, problem, suggestion):
    return dict(
        issue_id=f"{rule_id}:{location}",
        rule_id=rule_id,
        severity=severity,
        category=category,
        location=location,
        problem=problem,
        suggestion=suggestion,
        source="deterministic",
        validation={
            "deterministic": True,
            "status": "failed",
            "authoritative_severity": severity,
        },
    )

def _has_measurable_baseline_and_target(value):
    baseline = BASELINE_RE.search(value)
    target = TARGET_RE.search(value)
    if not baseline or not target:
        return False
    if baseline.start() < target.start():
        baseline_value = value[baseline.end():target.start()]
        target_value = value[target.end():]
    else:
        target_value = value[target.end():baseline.start()]
        baseline_value = value[baseline.end():]
    return bool(METRIC_RE.search(baseline_value) and METRIC_RE.search(target_value))

def deterministic_issues(prd):
    if not isinstance(prd, dict):
        raise ValueError("Reviewer input must be a PRD object.")
    issues=[]
    for field in ("title", "problem"):
        if not isinstance(prd.get(field), str) or not prd[field].strip():
            issues.append(_issue("PRD.REQUIRED_FIELD", "major", "schema", field, f"Required PRD field '{field}' is missing or invalid.", "Provide a non-empty string."))
    for key in REQUIRED_LISTS:
        if not isinstance(prd.get(key),list) or not prd[key]:
            issues.append(_issue("PRD.REQUIRED_SECTION", "major", "completeness", key, f"Required section '{key}' is empty or missing.", "Populate it with evidence-based content or explicitly explain why it is not applicable."))
        elif key != "user_stories":
            for i, value in enumerate(prd[key]):
                if not isinstance(value, str) or not value.strip():
                    location = f"{key}[{i}]"
                    issues.append(_issue("PRD.SECTION_ITEM_TYPE", "major", "schema", location, f"'{key}' entries must be non-empty strings.", "Provide a non-empty string value."))
    stories = prd.get("user_stories")
    for i,story in enumerate(stories if isinstance(stories, list) else []):
        if not isinstance(story, dict):
            location = f"user_stories[{i}]"
            issues.append(_issue("PRD.STORY_TYPE", "major", "schema", location, "User story must be an object.", "Provide as, want, so_that and acceptance_criteria fields."))
            continue
        for field in ("as","want","so_that"):
            if not isinstance(story.get(field), str) or not story[field].strip():
                location = f"user_stories[{i}].{field}"
                issues.append(_issue("PRD.STORY_FIELD", "major", "completeness", location, f"User story field '{field}' is missing.", "Specify the user, need and intended outcome."))
        criteria=story.get("acceptance_criteria") or []
        if not isinstance(criteria, list) or not criteria:
            location = f"user_stories[{i}].acceptance_criteria"
            issues.append(_issue("PRD.ACCEPTANCE_CRITERIA_REQUIRED", "major", "testability", location, "User story has no acceptance criteria.", "Add testable Given/When/Then criteria."))
            continue
        for j,criterion in enumerate(criteria):
            loc=f"user_stories[{i}].acceptance_criteria[{j}]"
            if not isinstance(criterion, str):
                issues.append(_issue("PRD.CRITERION_TYPE", "major", "schema", loc, "Acceptance criterion must be a string.", "Provide a Given/When/Then string."))
                continue
            text=str(criterion)
            if not GWT_RE.search(text):
                issues.append(_issue("PRD.CRITERION_GWT", "major", "testability", loc, "Acceptance criterion is not in Given/When/Then form.", "Specify precondition, action and observable result."))
            then = re.search(r"\bthen\b", text, re.I)
            outcome = text[then.end():] if then else text
            if not METRIC_RE.search(outcome) and not any(term in outcome.lower() for term in ("kimlik doğrulaması", "erişemez", "yetkisiz", "gösterilir", "engellenir")):
                issues.append(_issue("PRD.CRITERION_OUTCOME", "major", "testability", loc, "Acceptance criterion has no measurable threshold or quantity.", "Add a measurable threshold and test conditions where relevant."))
    metrics = prd.get("success_metrics")
    for i,metric in enumerate(metrics if isinstance(metrics, list) else []):
        if not isinstance(metric, str) or not _has_measurable_baseline_and_target(metric):
            location = f"success_metrics[{i}]"
            issues.append(_issue("PRD.SUCCESS_METRIC", "major", "testability", location, "Success metric lacks a measurable baseline and target.", "Define metric, baseline, target, measurement window and data source."))
    return issues

def _merge_findings(deterministic, llm_issues):
    merged = []
    positions = {}
    for source, findings in (("deterministic", deterministic), ("llm", llm_issues)):
        for finding in findings:
            key = finding["issue_id"].strip().casefold()
            evidence = dict(finding)
            if key not in positions:
                item = dict(finding)
                item["sources"] = [source]
                item["evidence"] = [evidence]
                positions[key] = len(merged)
                merged.append(item)
                continue

            item = merged[positions[key]]
            if SEVERITY_RANK[finding["severity"]] > SEVERITY_RANK[item["severity"]]:
                item["severity"] = finding["severity"]
            if source not in item["sources"]:
                item["sources"].append(source)
            item["evidence"].append(evidence)
            if item.get("validation") is None and finding.get("validation") is not None:
                item["validation"] = finding["validation"]
            if item.get("rule_id") is None and finding.get("rule_id") is not None:
                item["rule_id"] = finding["rule_id"]
    return merged

def review(prd):
    deterministic = deterministic_issues(prd)
    if llm.MOCK:
        res = mocks.review(prd)
    else:
        payload = dict(
            prd=prd,
            context=pm_agent.load_context(),
            deterministic_findings=[
                {key: issue[key] for key in ("issue_id", "rule_id", "severity", "category", "location", "problem")}
                for issue in deterministic
            ],
        )
        res = llm.call_json(SYS, json.dumps(payload, ensure_ascii=False), role="reviewer")
    if not isinstance(res, dict) or not isinstance(res.get("issues"), list):
        raise ValueError("Reviewer response must contain an issues list.")
    llm_issues = []
    for i, issue in enumerate(res["issues"]):
        if not isinstance(issue, dict):
            raise ValueError(f"Reviewer issue {i} must be an object.")
        if issue.get("severity") not in ("blocker", "major", "minor"):
            reason = "missing" if "severity" not in issue else "invalid"
            raise ValueError(f"Reviewer issue {i} has {reason} severity.")
        if not isinstance(issue.get("issue_id"), str) or not issue["issue_id"].strip():
            raise ValueError(f"Reviewer issue {i} is missing a valid issue_id.")
        for field in ("category", "location", "problem", "suggestion"):
            if not isinstance(issue.get(field), str) or not issue[field].strip():
                raise ValueError(f"Reviewer issue {i} is missing a valid {field}.")
        llm_issues.append({
            "issue_id": issue["issue_id"].strip(),
            "severity": issue["severity"],
            "category": issue["category"],
            "location": issue["location"],
            "problem": issue["problem"],
            "suggestion": issue["suggestion"],
            "source": "llm",
            "validation": None,
        })
    issues = _merge_findings(deterministic, llm_issues)
    unresolved_deterministic_major = any(
        issue.get("validation", {}).get("deterministic")
        and issue["validation"].get("status") == "failed"
        and issue["validation"].get("authoritative_severity") in ("blocker", "major")
        for issue in issues
    )
    passed = not unresolved_deterministic_major and not any(
        issue["severity"] in ("blocker", "major") for issue in issues
    )
    score = max(0, min(10, 10 - sum(
        3 if issue["severity"] == "blocker" else 2 if issue["severity"] == "major" else 1
        for issue in issues
    )))
    return dict(score=score, issues=issues, passed=passed)
