"""Validate a public review bundle; publish only after explicit human review.

No model/search call, business DB write, nutrition guess or automatic approval.
"""
import argparse
from datetime import date
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.services.external_recipe_reviews import validate_record,REGISTRY

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input',type=Path)
    parser.add_argument('--fetch-url',help='Approved publisher URL; creates an unreviewed receipt only')
    parser.add_argument('--document-output',type=Path)
    parser.add_argument('--output',type=Path,default=REGISTRY)
    parser.add_argument('--publish',action='store_true')
    parser.add_argument('--human-reviewed',action='store_true')
    parser.add_argument('--reviewer-code',help='Opaque reviewer identifier, not a family/profile name')
    args=parser.parse_args()
    if args.fetch_url:
        if args.publish or not args.document_output:parser.error('Fetching needs --document-output and cannot publish')
        from app.services.public_recipe_documents import fetch_document
        args.document_output.write_text(json.dumps(fetch_document(args.fetch_url),ensure_ascii=False,indent=2),encoding='utf-8')
        print('Unreviewed publisher receipt saved. Quantities/food identities/approval are not inferred.');return
    if not args.input:parser.error('--input is required to validate or review a bundle')
    raw=json.loads(args.input.read_text(encoding='utf-8'))
    validate_record(raw)
    if not args.publish:
        print('Fields and public snapshot citations valid; NOT approved or published.');return
    if not args.human_reviewed or not args.reviewer_code:
        parser.error('Publishing requires --human-reviewed and --reviewer-code after a human verifies the original sources, food identities and quantities.')
    raw.update(status='approved',human_review_confirmed=True,reviewed_by=args.reviewer_code,reviewed_at=date.today().isoformat())
    record=validate_record(raw,require_approval=True).model_dump()
    body=json.loads(args.output.read_text(encoding='utf-8')) if args.output.exists() else {'schema_version':'reviewed-external-recipes-v1','recipes':[]}
    if body.get('schema_version')!='reviewed-external-recipes-v1' or not isinstance(body.get('recipes'),list):raise ValueError('Invalid registry')
    if record not in body['recipes']:body['recipes'].append(record)
    temporary=args.output.with_suffix('.tmp')
    temporary.write_text(json.dumps(body,ensure_ascii=False,indent=2),encoding='utf-8');temporary.replace(args.output)
    print('Human-reviewed public recipe recorded. Current household restrictions and final confirmation are still required.')

if __name__=='__main__':main()
