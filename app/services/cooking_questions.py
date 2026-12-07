"""Evidence-bound local question replies. Never authorize ingredient changes."""
import re


def question_reply(text, context, *, changed=False, select_step=None):
    if re.search(r'알레르기|상했|익었|먹어도|안전|소비기한', text):
        return '제품 성분과 실제 식품 상태를 확인해야 해. 음성만으로 안전하다고 판단하지 않을게.', 'safety_confirmation_required'
    if '중력분' in text and '박력분' in text:
        return '밀가루 종류를 바꾸면 식감과 형태가 달라질 수 있어. 지금 요리와 사용할 제품을 확인해야 해.', 'cooking_context_required'
    if re.search(r'재료.*뭐|어떤.*재료', text):
        return '레시피의 기본 재료는 ' + ', '.join(i['name'] for i in context.get('base_ingredients', context['ingredients'])) + '이야. 변경 내용은 끝나면 함께 확인할게.', None
    if not changed and context.get('steps') and select_step:
        selected = select_step(text, context['steps'])
        if type(selected) is int and 0 <= selected < len(context['steps']):
            return context['steps'][selected], None
    return ('변경한 요리에는 원래 조리법이 그대로 맞지 않을 수 있어. 화면에서 조리법을 확인해 줘.' if changed else
            '화면의 검증된 조리법을 확인해 줘. 확인된 자료 없이 조리 방법을 지어내지는 않을게.'), 'question_not_grounded'
