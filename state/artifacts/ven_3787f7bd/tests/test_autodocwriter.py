from avc.autodocwriter import build_documentation
def test_basic_docs():
    res = build_documentation('def test(): pass', 'test.py')
    assert 'test.py' in res.title
    assert 'def test' in res.content
def test_todo_extraction():
    res = build_documentation('# TODO: Fix this\n# FIXME: Break this')
    assert len(res.todos) == 2
    assert 'TODO' in res.todos[0]