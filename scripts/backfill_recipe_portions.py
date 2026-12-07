"""Build a reviewable offline plan; never connects to or modifies a database."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.services.recipe_portions import BATCH, estimate, review_issues, weight_prediction


def plan(row):
    current=float(row['servings'])
    old_review=row['cooking'].get('인분추정',{})
    review=estimate(row) if old_review.get('status')=='estimated' else old_review
    servings=review.get('servings') or current
    issues=review_issues(row)
    prediction=weight_prediction({**row,'servings_status':'estimated' if old_review.get('status')=='estimated' else old_review.get('status')},servings)
    if issues:
        # A menu-type reference is honest when the ingredient batch is unreliable.
        prediction=weight_prediction({**row,'lines':[]},servings)
        prediction['issues']=issues
    return {'id':row['id'],'name':row['name'],'fingerprint':row['fingerprint'],
            'previous_servings':current,'servings':servings,'serving_review':review,
            'review_issues':issues,'weight_prediction':prediction,'batch_id':BATCH}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    result=[plan(r) for r in json.loads(args.input.read_text(encoding='utf8'))]
    if len({r['id'] for r in result})!=len(result):
        raise ValueError('레시피 ID 중복')
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps({'recipes':len(result),'servings_changed':sum(r['servings']!=r['previous_servings'] for r in result),
        'weight_predictions':sum(r['weight_prediction']['status']=='estimated' for r in result),
        'input_review_required':sum(bool(r['review_issues']) for r in result),
        'menu_type_predictions':sum(r['weight_prediction'].get('basis')=='menu_type_assumption' for r in result)},ensure_ascii=False))


if __name__=='__main__':main()
