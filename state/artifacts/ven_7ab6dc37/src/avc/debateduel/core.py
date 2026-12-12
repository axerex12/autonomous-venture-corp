import hashlib
import json
def score_argument(text, lexicon):
    score = 50
    if 40 <= len(text.split()) <= 180: score += 20
    if any(word in text.lower() for word in ['data', 'report', 'cite', 'study']): score += 30
    return min(100, score)
def generate_report_id(history):
    return hashlib.sha256(json.dumps(history).encode()).hexdigest()