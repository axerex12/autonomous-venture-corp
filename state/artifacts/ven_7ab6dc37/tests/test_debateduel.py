from src.avc.debateduel.core import score_argument, generate_report_id
def test_scoring():
    assert score_argument('Data shows that study is important', {}) >= 70
def test_id():
    assert len(generate_report_id([{'a':1}])) == 64