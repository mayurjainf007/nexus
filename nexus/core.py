import re
from dataclasses import dataclass

@dataclass(frozen=True)
class Requirement:
    id: str
    text: str

def extract_requirements(document: str) -> list[Requirement]:
    lines = [re.sub(r'^\s*(?:[-*]|\d+[.)])\s+', '', x).strip() for x in document.splitlines()]
    return [Requirement(f'REQ-{i:03}', line) for i, line in enumerate((x for x in lines if x), 1)]
