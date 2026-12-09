import pytest

from app.services.ai.dialogue_privacy import SensitiveDialogueError, sanitize


@pytest.mark.parametrize('text,token', [
    ('010-1234-5678로 연락해줘', '[전화번호]'),
    ('abc@example.com으로 보내줘', '[이메일]'),
    ('서울시 강남구 테헤란로 12로 와줘', '[주소]'),
    ('내 이름은 홍길동이야', '[이름]'),
    ('아빠가 당뇨병이 있어', '[건강정보]'),
])
def test_direct_identifiers_are_masked(text, token):
    value = sanitize(text)
    assert token in value
    assert all(secret not in value for secret in ('010-1234-5678', 'abc@example.com', '홍길동', '당뇨병'))


def test_cooking_constraints_survive_masking():
    assert sanitize('조리시간은 20분, 두부를 넣고 구매는 허용해줘') == '조리시간은 20분, 두부를 넣고 구매는 허용해줘'


