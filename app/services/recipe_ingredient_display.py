"""Render the catalog's gram display without using it for nutrition or stock."""


def recipe_ingredient_display(cooking):
    if not isinstance(cooking, dict):
        return None
    display = cooking.get('재료_g_표시')
    if not isinstance(display, dict) or not isinstance(display.get('items'), list):
        return None
    labels = []
    for item in display['items']:
        label = item['이름']
        if item.get('형태'):
            label += f" ({item['형태']})"
        grams = item.get('중량_g')
        prefix = '약 ' if item.get('추정') else ''
        if grams is None:
            subtotal = item.get('확인된_부분중량_g')
            amount = '분량 확인 필요' if subtotal is None else f'{prefix}{subtotal:g}g + 미확인 분량'
        else:
            amount = f'{prefix}{grams:g}g'
        labels.append(f'{label} {amount}')
    return ', '.join(labels) or None
