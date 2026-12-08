"""Minimize approved public excerpts before the unchanged privacy guard."""
import re
from .ai.privacy_gateway import API_KEY_PATTERN, DETAILED_HEALTH_PATTERN
from .substitution_search import approved_recipe_url


def clean_text(value):
    value = re.sub(r'<(?:script|style)\b[^>]*>.*?</(?:script|style)>', '', value, flags=re.I|re.S)
    value = re.sub(r'<[^>]+>', ' ', value)
    lines = []
    for line in value.splitlines():
        if re.search(r'^\s*(?:작성자|글쓴이|저자|연락처|전화|이메일|주소|author\b|by\s|contact\b|address\b)', line, re.I):
            continue
        line = re.sub(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', '[removed-email]', line)
        line = re.sub(r'(?<!\d)(?:\+82[- .]?)?0?1[016789][- .]?\d{3,4}[- .]?\d{4}(?!\d)', '[removed-phone]', line)
        line = API_KEY_PATTERN.sub('[removed-secret]', line)
        # A generic health article is not a participant diagnosis. Those topics
        # are unnecessary for culinary role/texture evidence, so omit them.
        line = DETAILED_HEALTH_PATTERN.sub('[removed-health-topic]', line)
        lines.append(line)
    return '\n'.join(lines).strip()


def clean_sources(sources):
    from .substitution_discovery import excerpt
    # A single source must fit the existing small local inspector context too;
    # batching cannot bound an oversized individual source. Retain original
    # search evidence in its search cache; quotations use these exact excerpts.
    return [{'url': s['url'], 'title': excerpt(clean_text(s['title']),140),
             'snippet': excerpt(clean_text(s['snippet']),400,culinary=True)}
            for s in sources if approved_recipe_url(s.get('url'))]
