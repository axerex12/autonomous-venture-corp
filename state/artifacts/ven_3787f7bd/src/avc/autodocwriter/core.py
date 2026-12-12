import ast, re, json, html

def parse_code(source_text):
    findings = re.findall(r'(?:#|//|''')\s*(NOTE|INFO):?\s*(.*)', source_text, re.IGNORECASE)
    return {"findings": [{"type": f[0].upper(), "text": html.escape(f[1])} for f in findings]}

def validate_input(text):
    return len(text) < 512000
