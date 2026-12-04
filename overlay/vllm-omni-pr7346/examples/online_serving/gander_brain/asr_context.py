"""Small workspace-local vocabulary for ASR; never inspect document contents."""
from pathlib import Path
import re
import time

_EXTENSIONS = {'.md', '.txt', '.doc', '.docx', '.pdf', '.pptx', '.xlsx', '.csv', '.py', '.json', '.yaml', '.yml'}


def is_context_echo(text, context):
    """Detect a copied vocabulary prompt, not a genuine spoken single term."""
    def normalize(value):
        return ''.join(c for c in value.casefold() if c.isalnum())

    output = normalize(text)
    vocabulary = normalize(context)
    if not vocabulary or not output:
        return False
    for label in ('参考词汇', '参考词', '热词', 'reference vocabulary'):
        prefix = normalize(label)
        if output.startswith(prefix) and output[len(prefix):] in vocabulary:
            return True
    terms = [term for term in re.split(r'[、，,；;\n]+', context) if term.strip()]
    return len(terms) > 1 and output == vocabulary


class WorkspaceVocabulary:
    def __init__(self, workspace, ttl=5):
        self.root = Path(workspace)
        self.ttl = ttl
        self.cached = ''
        self.expires = 0

    def __call__(self):
        now = time.monotonic()
        if now < self.expires:
            return self.cached
        self.expires = now + self.ttl
        candidates = []
        try:
            # Root files only: bounded, no recursive scan or private file contents.
            from itertools import islice
            for entry in islice(self.root.iterdir(), 128):
                if entry.is_symlink() or not entry.is_file() or entry.suffix.lower() not in _EXTENSIONS:
                    continue
                stem = re.sub(r'[^\u3400-\u9fffA-Za-z0-9 _-]', ' ', entry.stem).strip()
                stem = re.sub(r'[_-]+', ' ', stem)
                stem = ' '.join(stem.split())
                if 3 <= len(stem) <= 48 and not stem.isdigit():
                    candidates.append((entry.stat().st_mtime_ns, stem))
        except OSError:
            return self.cached
        terms = []
        for _, stem in sorted(candidates, reverse=True):
            if stem not in terms and len('、'.join(terms + [stem])) <= 240:
                terms.append(stem)
            if len(terms) >= 8:
                break
        self.cached = '、'.join(terms)
        return self.cached
