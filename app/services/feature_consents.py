"""Versioned, withdrawable service choices; one calendar year per grant."""
from datetime import datetime, timezone

VERSIONS={'voice_reminders':'voice-reminders-v1','report_ai':'report-ai-v1'}


def now_utc():return datetime.now(timezone.utc)


def state(profile,scope,*,now=None):
    if scope not in VERSIONS:raise ValueError('동의 항목을 확인해 주세요.')
    from .lg_kini_repository import obj
    now=now or now_utc()
    value=obj(obj(obj(profile).get('feature_consents')).get(scope))
    active=False
    try:
        granted=datetime.fromisoformat(value['granted_at'])
        expires=datetime.fromisoformat(value['expires_at'])
        active=(value.get('decision')=='granted' and value.get('version')==VERSIONS[scope]
                and granted.utcoffset() is not None and expires.utcoffset() is not None
                and granted<=now<expires)
    except (KeyError,ValueError,TypeError):pass
    return {'granted':active,'version':VERSIONS[scope],
            'expires_at':value.get('expires_at'),
            'renewal_required':value.get('decision')=='granted' and not active}


def states(profile):
    now = now_utc()
    return {scope: state(profile, scope, now=now) for scope in VERSIONS}


def decision(scope,granted,*,now=None):
    if scope not in VERSIONS or type(granted) is not bool:raise ValueError('동의 항목을 확인해 주세요.')
    now=now or now_utc()
    if not granted:return {'decision':'withdrawn','version':VERSIONS[scope],'withdrawn_at':now.isoformat()}
    try:expires=now.replace(year=now.year+1)
    except ValueError:expires=now.replace(year=now.year+1,day=28)
    return {'decision':'granted','version':VERSIONS[scope],
            'granted_at':now.isoformat(),'expires_at':expires.isoformat()}
