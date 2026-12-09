"""Minimize personal data before recommendation dialogue reaches an external model."""
import re


class SensitiveDialogueError(ValueError):
    """The utterance still contains a value that must not leave KINI."""


_PHONE = re.compile(r"(?<!\d)(?:0\d{1,2}[- .]?\d{3,4}[- .]?\d{4})(?!\d)")
_EMAIL = re.compile(r"(?i)(?<![\w.+-])([\w.+-]+@[\w-]+(?:\.[\w-]+)+)(?![\w.-])")
_ADDRESS = re.compile(
    r"(?:[가-힣A-Za-z0-9· .-]{1,30}(?:시|도|군|구|읍|면|동|로|길)\s*\d{1,5}(?:[- ]\d{1,5})?)"
)
_NAME = re.compile(r"(?:이름|성명)\s*(?:은|는|이|가|:)?\s*[가-힣]{2,4}")
_HONORIFIC_NAME = re.compile(r"(?<![가-힣])(?P<name>[가-힣]{2,4})(?:님|씨)(?![가-힣])")
_HEALTH = re.compile(
    r"(?:건강(?:상태)?|질환|병력|알레르기|당뇨병?|고혈압|혈압|혈당|천식|임신|우울증|ADHD|암|진단|처방|복용(?:약|중)?|약물)"
)


def sanitize(text: str) -> str:
    """Mask direct identifiers and reject unmasked sensitive remnants.

    Cooking times, ingredient names, and purchase conditions are deliberately
    untouched. The original text remains available to the local flow only.
    """
    if not isinstance(text, str) or not text.strip():
        raise SensitiveDialogueError("empty_dialogue")
    value = _PHONE.sub("[전화번호]", text)
    value = _EMAIL.sub("[이메일]", value)
    value = _ADDRESS.sub("[주소]", value)
    value = _NAME.sub("[이름]", value)
    value = _HONORIFIC_NAME.sub("[이름]", value)
    value = _HEALTH.sub("[건강정보]", value)

    # A malformed or obfuscated identifier must fail closed rather than being
    # sent to the provider. Masked placeholders are intentionally allowed.
    unmasked = re.sub(r"\[(?:전화번호|이메일|주소|이름|건강정보)\]", "", value)
    residual = (
        _PHONE.search(unmasked)
        or _EMAIL.search(unmasked)
        or _ADDRESS.search(unmasked)
        or _NAME.search(unmasked)
        or _HONORIFIC_NAME.search(unmasked)
        or _HEALTH.search(unmasked)
    )
    if residual:
        raise SensitiveDialogueError("sensitive_dialogue")
    return value
