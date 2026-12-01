"""Read-only published corpus audit. No model/search calls or family reads."""
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from app.services.postgres_repository import connect_postgres
from app.services.recipe_combinations import CombinationIndex


def audit():
    db=connect_postgres()
    try:
        db.execute('SET TRANSACTION READ ONLY')
        index=CombinationIndex(db)
        admitted=[]
        for row in index.rows:
            context={'wire':{'recipe_title':row['name'],'ingredients_text':row['ingredients_text']},
                'ingredients':[],'provenance':{'recipe_external_id':row['external_id'],'release_id':index.release_id}}
            result=index.check(context)
            if result['supported']:
                admitted.append({'recipe_id':row['external_id'],'name':row['name'],
                    'other_recipe_count':result['other_recipe_count']})
        return {'actual_supabase':True,'read_only':True,'supabase_writes':0,'external_ai_search_calls':0,
            'published_recipes':len(index.rows),'fully_parsed_recipes':sum(p.complete for _,p in index.parsed),
            'admitted_core_pair_menus':len(admitted),'admitted_examples':admitted[:5],
            'scope':'core_pair_in_dish_family',
            'minimum_other_recipes':3}
    finally:
        db.rollback(); db.close()


if __name__=='__main__':
    print(json.dumps(audit(),ensure_ascii=False))
