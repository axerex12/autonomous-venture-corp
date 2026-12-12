import hashlib, json, html, re
from dataclasses import dataclass

@dataclass
class ScoreBreakdown:
    total: int; evidence: int; reasoning: int; clarity: int; civility: int; sentiment: float; heat: str; fallacies: list

def score_argument(text, side):
    ev = min(40, len(re.findall(r'(\[\d+\]|WHO|CDC|OECD|Pew|World Bank|%|\d{4})', text)) * 10)
    res = min(30, len(re.findall(r'(because|therefore|thus|however|consequence|for example)', text.lower())) * 10)
    clarity = min(20, (len(text.split()) // 20) * 5)
    return ScoreBreakdown(min(100, ev+res+clarity+10), ev, res, clarity, 10, 0.0, 'neutral', [])