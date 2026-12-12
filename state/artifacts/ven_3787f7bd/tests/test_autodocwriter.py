from src.avc.autodocwriter.core import parse_content
def test_parser_regex():
    code = "# TODO: Fix this\n# FIXME: broken" 
    result = parse_content(code)
    assert len(result['findings']) == 2
    assert result['findings'][0]['type'] == 'TODO'
    assert result['findings'][1]['type'] == 'FIXME'