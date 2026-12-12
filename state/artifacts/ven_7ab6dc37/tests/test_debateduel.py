from src.avc.debateduel.core import score_argument

def test_scoring():
    s = score_argument('According to WHO [1], 50% of research says yes.', 'A')
    assert s.evidence > 0
    assert s.total <= 100