import ast, json, html, re, dataclasses
from typing import List, Optional
@dataclasses.dataclass
class DocData:
    title: str
    content: str
    todos: List[str]
    engine: str = 'deterministic-offline'
def build_documentation(source: str, filename: Optional[str] = None, language: Optional[str] = None) -> DocData:
    todos = re.findall(r'(TODO|FIXME|HACK):.*', source, re.IGNORECASE)
    return DocData(title=filename or 'Untitled', content=html.escape(source), todos=todos)