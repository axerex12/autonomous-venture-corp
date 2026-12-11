def check_compliance(mission, budget_text, keywords):
    checks = {}
    checks['mission_defined'] = len(mission) > 5
    checks['budget_has_currency'] = '$' in budget_text or any(c.isdigit() for c in budget_text)
    checks['keywords_match'] = any(k in mission.lower() for k in keywords)
    return checks