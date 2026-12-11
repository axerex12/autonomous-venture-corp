from src.avc.grantpilot.core import check_compliance

def test_compliance():
    res = check_compliance('community health', '$5000', ['health'])
    assert res['mission_defined'] is True
    assert res['budget_has_currency'] is True
    assert res['keywords_match'] is True
    res_fail = check_compliance('', '', ['health'])
    assert res_fail['mission_defined'] is False
    assert res_fail['keywords_match'] is False