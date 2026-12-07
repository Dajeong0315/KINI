"""Offline serving estimates; current shared rules, no database access."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.recipe_portions import BATCH, estimate, grams, group, kind


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    rows = json.loads(args.input.read_text(encoding='utf-8'))
    result = [estimate(row) for row in rows]
    if len({r['id'] for r in result}) != len(result):
        raise ValueError('Duplicate recipe IDs')
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'recipes': len(result), 'estimated': sum(r['servings'] is not None for r in result),
                      'unresolved': sum(r['servings'] is None for r in result)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
