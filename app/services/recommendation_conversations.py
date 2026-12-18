"""Opt-in LG_KINI recommendation text history; no DDL or background execution.

The DB owns conditions and revisions. No lock spans inference. A durable
confirmation is claimed once; an interrupted execution is never auto-replayed.
"""
from .recipe_cuisine import CUISINE_LABELS
from copy import deepcopy
import hashlib
import json
import os
import re
from uuid import uuid4

from .lg_kini_repository import obj
from .private_ids import uuid_id as uid, recommendation_id
from .private_nonces import nonce_uuid, server_nonce
from .recommendation_storage import (enabled as compact_storage, conditions_for_runtime,
    conditions_for_storage, changed_for_storage, changed_for_runtime)
from .recommendation_refinement import refine, exclude_prior_menus, preference_labels

NOTICE = 'voice-text-30d-v1'
POLICY = 'voice-text-30d-v1'


def assistant_content(answer, before, after):
    """Store transient ordering context with the assistant reply, not the profile.

    compact_v2 keeps a closed set of hard condition keys. The versioned message
    expires with its turn. Only server-created assistant messages are decoded.
    """
    if not before and not after:
        return answer
    return json.dumps({'kini_reply_v1':answer,'before':before,'after':after},
                      ensure_ascii=False,separators=(',',':'))


def read_assistant(content):
    if not content.startswith('{"kini_reply_v1":'):
        return content, [], []
    item = json.loads(content)
    return item['kini_reply_v1'], item['before'], item['after']


def short_ids():
    """Enable only after the reviewed conversation-ID migration has committed."""
    return os.getenv('KINI_CONVERSATION_IDS') == 'short_v1'


def identifier(value, prefix):
    text = str(value)
    return text if short_ids() and re.fullmatch(prefix + r'[0-9]{6}', text) else uid(value)


def nonce(row):
    return nonce_uuid(row.get('request_key') or row['id'])


class ConversationError(Exception):
    def __init__(self, code, status=409):
        self.code, self.status = code, status


def enabled():
    return (os.getenv('KINI_DB_CONTRACT') == 'lg_kini_v2'
            and os.getenv('KINI_VOICE_TEXT_STORAGE') == '1'
            and os.getenv('KINI_VOICE_RETENTION_READY') == '1')


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
        ensure_ascii=False).encode()).hexdigest()


def normalized_request(data):
    allowed = {'turn_id', 'base_revision', 'action', 'text', 'input_mode', 'confirmed_turn_id', 'external_dialogue_consent'}
    if not isinstance(data, dict) or set(data)-allowed:
        raise ValueError('발화 요청 형식을 확인해 주세요.')
    result = {'turn_id': identifier(data['turn_id'], 'CT'), 'base_revision': data['base_revision'],
        'action': data['action'], 'text': data['text'], 'input_mode': data['input_mode'],
        'confirmed_turn_id': identifier(data['confirmed_turn_id'], 'CT') if data.get('confirmed_turn_id') else None}
    if (type(result['base_revision']) is not int or result['base_revision'] < 0
            or result['action'] not in {'refine', 'confirm', 'cancel', 'end'}
            or result['input_mode'] not in {'voice', 'text'}
            or not isinstance(result['text'], str) or not 0 < len(result['text'].strip()) <= 1000
            or ((result['action'] == 'confirm') != bool(result['confirmed_turn_id']))):
        raise ValueError('발화 요청 형식을 확인해 주세요.')
    if os.getenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','local')=='openai' and data.get('external_dialogue_consent') is True:
        result['external_dialogue_consent']=True
    result['text'] = result['text'].strip()
    # Control actions are explicit commands, never an arbitrary text interpreted
    # as consent merely because a caller supplied action=confirm.
    compact = re.sub(r'[\s.!?。,，]', '', result['text'])
    controls = {
        'confirm': r'(?:네|예|응|그래|좋아|좋아요|맞아|맞아요|확인|추천해줘|그렇게해줘|그대로추천해줘|(?:좋아(?:요)?|응|네|그래)?(?:그|이)조건으로(?:다시)?추천해(?:줘(?:요)?|주세요)|(?:아니(?:요)?)?(?:지금)?좋아(?:요)?(?:이대로|그대로)(?:진행|추천)해(?:줘(?:요)?|주세요))',
        'cancel': r'(?:아니|아니요|취소|적용하지마)',
        'end': r'(?:그만|종료|대화종료|끝내줘)',
    }
    if result['action'] in controls and not re.fullmatch(controls[result['action']], compact):
        raise ValueError('명시적인 확인·취소·종료가 필요합니다.')
    return result


class Conversations:
    def __init__(self, repo, model, *, parser=None, execute=None):
        self.repo, self.db, self.account = repo, repo.db, repo.account_id
        self.model, self.parser, self.execute = model, parser, execute

    def has_dialogue_consent(self):
        from .lg_kini_api import dialogue_consent
        row = self.db.execute('SELECT settings FROM kini_private.accounts WHERE id=?', (self.account,)).fetchone()
        return dialogue_consent(dict(row) if row else {})

    def session(self, session_id, *, lock=False):
        value = identifier(session_id, 'CV')
        column = 'request_key' if short_ids() and not value.startswith('CV') else 'id'
        row = self.db.execute('SELECT * FROM kini_private.conversation_sessions '
            'WHERE account_id=? AND '+column+'=?' + (' FOR UPDATE' if lock else ''),
            (self.account, server_nonce(value) if column=='request_key' else value)).fetchone()
        if not row:
            raise PermissionError('대화에 접근할 수 없습니다.')
        return dict(row)

    def latest(self, session):
        if not session['current_revision']:
            return None
        row = self.db.execute('SELECT * FROM kini_private.conversation_turns '
            'WHERE account_id=? AND session_id=? AND revision=? AND expires_at>CURRENT_TIMESTAMP',
            (self.account, str(session['id']), session['current_revision'])).fetchone()
        if not row:
            raise ConversationError('conversation_expired', 410)
        return dict(row)

    def source_conditions(self, session):
        if not session['source_recommendation_id']:
            raise ConversationError('source_recommendation_removed', 410)
        conditions = self.repo.recommendation_conditions(session['source_recommendation_id'])
        return self.model.model_validate({k:v for k,v in conditions.items()
            if k in self.model.model_fields}).model_dump(mode='json')

    def start(self, data):
        if set(data) != {'session_id', 'request_id', 'storage_notice_version'} or data['storage_notice_version'] != NOTICE:
            raise ValueError('저장 안내를 확인해 주세요.')
        sid, rid = uid(data['session_id']), recommendation_id(data['request_id'])
        with self.db:
            self.repo.recommendation_identity(rid)
            column = 'request_key' if short_ids() else 'id'
            self.db.execute('INSERT INTO kini_private.conversation_sessions '
                '('+column+',account_id,source_recommendation_id,storage_notice_version) VALUES (?,?,?,?) '
                'ON CONFLICT DO NOTHING', (server_nonce(sid) if column=='request_key' else sid, self.account, rid, NOTICE))
            session = self.session(sid)
            if str(session['source_recommendation_id']) != rid or session['storage_notice_version'] != NOTICE:
                raise ConversationError('session_payload_mismatch')
        return {'session_id': str(session['id']), 'session_request_key':nonce(session), 'source_request_id': rid, 'revision':session['current_revision'],
            'status':session['status'], 'retention_policy_version':POLICY}

    def response(self, turn, *, session=None):
        parent = session or self.session(turn['session_id'])
        messages = self.db.execute('SELECT role,content FROM kini_private.conversation_messages '
            'WHERE account_id=? AND session_id=? AND turn_id=? AND expires_at>CURRENT_TIMESTAMP '
            'ORDER BY sequence_no', (self.account, str(turn['session_id']), str(turn['id']))).fetchall()
        answer, old_prefs, prefs = read_assistant(next((m['content'] for m in messages if m['role'] == 'assistant'), ''))
        status = ('conditions_proposed' if turn['decision_status'] == 'proposed' and
            turn['interpretation_status'] == 'success' else 'clarification_required')
        after = obj(turn['conditions_after'])
        changed = obj(turn['changed_fields'],list)
        if 'menu' in after:
            source = self.source_conditions(parent)
            before = self.model.model_validate(conditions_for_runtime(turn['conditions_before'], self.account, source['participant_ids'])).model_dump(mode='json')
            after = self.model.model_validate(conditions_for_runtime(after, self.account, source['participant_ids'])).model_dump(mode='json')
            changed = changed_for_runtime(before,after)
            after['ranking_preferences'] = prefs
            if prefs != old_prefs:
                changed.append('ranking_preferences')
        result = {'session_id':str(turn['session_id']), 'turn_id':str(turn['id']),
            'turn_request_key':nonce(turn), 'session_request_key':nonce(parent),
            'revision':turn['revision'], 'action':turn['action'], 'status':status,
            'conditions':after, 'changed_fields':changed,
            'execution_status':turn['execution_status'], 'answer':answer, 'question':answer,
            'message':answer, 'reason_code':turn['reason_code'],
            'confirmation_offered':turn['reason_code']!='held'}
        if turn['result_recommendation_id']:
            result['result_request_id'] = str(turn['result_recommendation_id'])
        elif turn['action']=='confirm':
            saved=self.db.execute('SELECT id FROM kini_private.recommendations WHERE account_id=? AND request_key=?',
                (self.account,server_nonce(nonce(turn)))).fetchone()
            if saved:
                result.update(execution_status='succeeded',result_request_id=str(saved['id']))
            elif turn['execution_status']=='processing':
                stale=self.db.execute("SELECT created_at<CURRENT_TIMESTAMP-interval '2 minutes' AS stale "
                    'FROM kini_private.conversation_turns WHERE account_id=? AND id=?',
                    (self.account,str(turn['id']))).fetchone()
                if stale and stale['stale']: result['execution_status']='unknown'
        return result

    def lookup_turn(self, sid, tid, *, live=True):
        value = identifier(tid, 'CT')
        column = 'request_key' if short_ids() and not value.startswith('CT') else 'id'
        row = self.db.execute('SELECT * FROM kini_private.conversation_turns '
            'WHERE account_id=? AND session_id=? AND '+column+'=?' +
            (' AND expires_at>CURRENT_TIMESTAMP' if live else ''),
            (self.account, sid, server_nonce(value) if column=='request_key' else value)).fetchone()
        return dict(row) if row else None

    def read_turn(self, sid, tid):
        session = self.session(sid)
        return self.lookup_turn(str(session['id']), tid)

    def apply(self, sid, raw):
        data = normalized_request(raw)
        # Short read transaction; commit even the authorization SELECTs before
        # invoking a model. A concurrent request must win with the same revision.
        with self.db:
            session = self.session(sid, lock=True)
            sid = str(session['id'])
            if data['turn_id'].startswith('CT'):
                existing_identity = self.lookup_turn(sid, data['turn_id'], live=False)
                data['turn_id'] = nonce(existing_identity) if existing_identity else uid(data['turn_id'])
            if data['confirmed_turn_id'] and data['confirmed_turn_id'].startswith('CT'):
                proposal_identity = self.lookup_turn(sid, data['confirmed_turn_id'], live=False)
                data['confirmed_turn_id'] = nonce(proposal_identity) if proposal_identity else uid(data['confirmed_turn_id'])
            # The old UUID payload is the immutable retry identity, not the CV/CT display identity.
            digest = fingerprint(data)
            effective_consent = data.get('external_dialogue_consent') is True or self.has_dialogue_consent()
            if (os.getenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','local') == 'openai'
                    and data['action'] == 'refine'
                    and not effective_consent):
                raise ConversationError('dialogue_consent_required', 403)
            old = self.lookup_turn(sid, data['turn_id'])
            if old:
                if old['payload_hash'] != digest:
                    raise ConversationError('turn_payload_mismatch')
                return self.response(old, session=session)
            if self.db.execute('SELECT id FROM kini_private.recommendations WHERE account_id=? AND request_key=?',
                    (self.account,server_nonce(data['turn_id']))).fetchone():
                raise ConversationError('turn_id_already_used')
            if session['status'] != 'active':
                raise ConversationError('conversation_ended', 410)
            if session['current_revision'] != data['base_revision']:
                raise ConversationError('stale_revision')
            last = self.latest(session)
            if last and last['action'] == 'confirm':
                raise ConversationError('confirmation_already_claimed')
            original = self.source_conditions(session)
            previous = obj(last['conditions_after']) if last else original
            if 'menu' in previous:
                previous = conditions_for_runtime(previous,self.account,original['participant_ids'])
            base = self.model.model_validate(previous).model_dump(mode='json')
            prior = self.db.execute("SELECT content FROM kini_private.conversation_messages "
                "WHERE account_id=? AND session_id=? AND role='user' AND expires_at>CURRENT_TIMESTAMP "
                'ORDER BY sequence_no DESC LIMIT 4', (self.account,sid)).fetchall()
            prior = [r['content'] for r in reversed(prior)]
            answers=self.db.execute("SELECT content FROM kini_private.conversation_messages "
                "WHERE account_id=? AND session_id=? AND role='assistant' AND expires_at>CURRENT_TIMESTAMP "
                'ORDER BY sequence_no DESC LIMIT 4',(self.account,sid)).fetchall()
            replies=[read_assistant(r['content']) for r in reversed(answers)]
            answers=[answer[:500] for answer,_,_ in replies]
            if replies and 'ranking_preferences' in base:
                base=self.model.model_validate({**base,'ranking_preferences':replies[-1][2]}).model_dump(mode='json')
        action=data['action']; audit={}; after=deepcopy(base); changed=[]
        interpretation='not_applicable'; decision='not_applicable'; reason=None
        answer='음성 조건 조정을 마쳤어요.'; execution='not_requested'
        if action == 'refine':
            try:
                hold=re.fullmatch(r'(?:아니(?:요)?)?(?:아직)?(?:다시)?추천(?:하지마(?:요)?|하지말아줘(?:요)?|하지말아주세요)',
                    re.sub(r'[\s.!?。,，]','',data['text']))
                if hold:
                    reason='held'
                    result={'status':'conditions_proposed','conditions':deepcopy(base),
                        'message':'지금은 다시 추천하지 않고 기존 메뉴와 변경안을 유지할게요.'}
                    audit.update(parser_type='rule',parser_version='conversation-controls-v1',extracted_changes={})
                else:
                    result=refine(base,data['text'],prior_turns=prior,prior_answers=answers,source_conditions=original,
                        proposal_ready=bool(last and last['decision_status']=='proposed' and last['interpretation_status']=='success'),
                        awaiting_clarification=bool(last and last['interpretation_status']!='success'),
                        parser=self.parser,model=self.model,audit=audit,
                        external_dialogue_consent=effective_consent)
                    semantic=result.get('action')
                    if semantic in {'confirm','cancel','end'}:
                        action=semantic
                        if semantic=='confirm': data['confirmed_turn_id']=nonce(last)
                    if semantic in {'hold','explain'}: hold=True
                    if semantic=='hold': reason='held'
                interpretation='success' if result['status']=='conditions_proposed' else 'clarification_required'
                answer=result.get('question') or result.get('message')
                if interpretation=='success':
                    after=result['conditions']; decision='proposed'
                    if not hold:
                        after={**after,'excluded_recipe_ids':[],'excluded_catalog_recipe_ids':[]}
                        if 'different' in after.get('ranking_preferences',[]):
                            exclude_prior_menus(after,self.repo.recommendation(session['source_recommendation_id']))
                    changed=[k for k in after if after[k]!=base.get(k)]
                    if not hold:
                        focus={'higher_protein':'단백질 늘리기','higher_fiber':'식이섬유 늘리기',
                            'lower_sodium':'나트륨 줄이기','lower_carbohydrate':'탄수화물 줄이기'}
                        detail=[f"{after['cook_time_limit_minutes']}분 이내" if after['cook_time_limit_minutes'] else '시간 제한 없음',
                            '부족한 재료 구매 허용' if after['purchase_allowed'] else '보유 재료 사용']
                        if after.get('cuisine'): detail.append(CUISINE_LABELS[after['cuisine']]+' 위주')
                        if after.get('desired_menu'): detail.append(after['desired_menu'])
                        if after.get('ranking_preferences'): detail.append(preference_labels(after)+' 우선')
                        for key,label in [('required_ingredients','필수 포함'),('featured_ingredients','중심 요리'),('excluded_ingredients','제외')]:
                            if after[key]: detail.append(', '.join(after[key])+' '+label)
                        detail.extend(focus[k] for k in after['nutrition_focus'])
                        answer=', '.join(detail)+'로 이해했어요. 수정한 조건으로 다시 추천해드릴까요?'
                        if len(answer)>480:
                            answer='시간·재료·영양 조건 변경안을 화면에 표시했어요. 내용을 확인한 뒤 다시 추천할까요?'
                else: reason=audit.get('reason_code','unsupported')
            except Exception:
                interpretation='failed'; reason='interpretation_unavailable'
                answer='조건 해석을 완료하지 못했어요. 기존 메뉴와 마지막 조건은 유지됩니다.'
        if action == 'confirm':
            if (not last or nonce(last)!=data['confirmed_turn_id'] or
                    last['decision_status']!='proposed' or last['interpretation_status']!='success'):
                raise ConversationError('confirmation_requires_current_proposal')
            decision='confirmed'; execution='processing'
            answer='확인한 조건으로 추천을 요청했어요. 결과가 불명확하면 처리 상태를 조회해 주세요.'
        elif action == 'cancel':
            after=original; decision='cancelled'; changed=[k for k in after if after[k]!=base.get(k)]
            answer='변경안을 취소했어요. 기존 추천 조건으로 돌아갑니다.'
        if action!='refine':
            interpretation='not_applicable';reason=None
            audit={}
            if action=='end':decision='not_applicable'
        with self.db:
            current=self.session(sid,lock=True)
            old=self.lookup_turn(sid,data['turn_id'])
            if old:
                if old['payload_hash']!=digest: raise ConversationError('turn_payload_mismatch')
                return self.response(old, session=current)
            if current['current_revision']!=data['base_revision'] or current['status']!='active':
                raise ConversationError('stale_revision')
            self.latest(current)  # Recheck expiry after inference.
            revision=data['base_revision']+1
            stored_base,stored_after,stored_changed = base,after,changed
            extracted = audit.get('extracted_changes',{})
            if compact_storage():
                ingredients = self.repo.condition_ingredient_names(base, after)
                stored_base = conditions_for_storage(base,ingredients)
                stored_after = conditions_for_storage(after,ingredients)
                stored_changed = changed_for_storage(changed)
                extracted = {key:stored_after[key] for key in changed_for_storage(extracted)}
            column = 'request_key' if short_ids() else 'id'
            inserted = self.db.execute('INSERT INTO kini_private.conversation_turns '
                '('+column+',account_id,session_id,base_revision,revision,action,parser_type,parser_version,'
                'extracted_changes,changed_fields,conditions_before,conditions_after,interpretation_status,'
                'decision_status,reason_code,confirmed_turn_id,execution_status,payload_hash) '
                'VALUES (?,?,?,?,?,?,?,?,?::jsonb,?::jsonb,?::jsonb,?::jsonb,?,?,?,?,?,?) '
                'ON CONFLICT DO NOTHING RETURNING id',
                (server_nonce(data['turn_id']) if column=='request_key' else data['turn_id'],self.account,sid,data['base_revision'],revision,action,
                 audit.get('parser_type'),audit.get('parser_version'),json.dumps(extracted,ensure_ascii=False),
                 json.dumps(stored_changed),json.dumps(stored_base,ensure_ascii=False),json.dumps(stored_after,ensure_ascii=False),interpretation,decision,reason,
                 str(last['id']) if action=='confirm' else None,execution,digest)).fetchone()
            if not inserted:
                duplicate = self.lookup_turn(sid, data['turn_id'])
                if duplicate and duplicate['payload_hash']==digest:
                    return self.response(duplicate, session=current)
                raise ConversationError('turn_id_already_used')
            stored_turn_id = str(inserted['id'])
            content_text=assistant_content(answer,base.get('ranking_preferences',[]),after.get('ranking_preferences',[]))
            for offset,role,mode,content in ((1,'user',data['input_mode'],data['text']), (2,'assistant','system',content_text)):
                self.db.execute('INSERT INTO kini_private.conversation_messages '
                    '(account_id,session_id,turn_id,sequence_no,role,input_mode,content,expires_at) '
                    "VALUES (?,?,?,?,?,?,?,CURRENT_TIMESTAMP+interval '720 hours')",
                    (self.account,sid,stored_turn_id,revision*2+offset-2,role,mode,content))
            self.db.execute('UPDATE kini_private.conversation_sessions SET current_revision=?,last_activity_at=clock_timestamp(),'
                'status=?,ended_at=CASE WHEN ? THEN clock_timestamp() ELSE NULL END WHERE account_id=? AND id=?',
                (revision,'ended' if action in {'end','confirm'} else 'active',action in {'end','confirm'},self.account,sid))
        published = None
        if action == 'confirm':
            # Claim has committed. Neither a duplicate request nor history GET
            # can call execute again, including after a worker timeout/crash.
            try:
                result=self.execute(after,data['turn_id'])
            except Exception:
                with self.db:
                    self.db.execute("UPDATE kini_private.conversation_turns SET execution_status='unknown' "
                        'WHERE account_id=? AND session_id=? AND id=?', (self.account,sid,stored_turn_id))
            else:
                with self.db:
                    self.db.execute("UPDATE kini_private.conversation_turns SET execution_status='succeeded',result_recommendation_id=? "
                        'WHERE account_id=? AND session_id=? AND id=?',
                        (recommendation_id(result['request_id']),self.account,sid,stored_turn_id))
                published = result
        with self.db:
            parent = self.session(sid)
            reply = self.response(self.lookup_turn(sid,data['turn_id']), session=parent)
        # Only this fresh, revalidated publication can accompany a confirmation.
        # Replay and recovery still go through the scoped recommendation GET.
        if (published and reply['execution_status'] == 'succeeded'
                and reply.get('result_request_id') == published['request_id']
                and published.get('participant_ids') == after['participant_ids']
                and published.get('status') in {'recommendations_available', 'no_safe_recommendation'}):
            from .recommendation_storage import OUTCOME_KEYS
            public = (*OUTCOME_KEYS, 'request_id', 'participant_ids', 'recommendations', 'allergy_review_candidates')
            reply['recommendation'] = {key: published[key] for key in public if key in published}
        return reply

    def history(self, sid, *, after_revision=0):
        if type(after_revision) is not int or after_revision<0: raise ValueError()
        with self.db:
            session=self.session(sid)
            sid=str(session['id'])
            visible = self.db.execute('SELECT EXISTS (SELECT 1 FROM kini_private.conversation_turns '
                'WHERE account_id=? AND session_id=? AND expires_at>CURRENT_TIMESTAMP) AS live_turns, '
                "?='active' AND ?=0 AND ?::timestamptz>CURRENT_TIMESTAMP-interval '720 hours' AS recoverable_start",
                (self.account,sid,session['status'],session['current_revision'],session['last_activity_at'])).fetchone()
            if not (visible['live_turns'] or visible['recoverable_start']):
                raise ConversationError('conversation_expired',410)
            rows=self.db.execute('SELECT * FROM kini_private.conversation_turns '
                'WHERE account_id=? AND session_id=? AND revision>? AND expires_at>CURRENT_TIMESTAMP '
                'ORDER BY revision LIMIT 51',(self.account,sid,after_revision)).fetchall()
            turns=[self.response(dict(r), session=session) for r in rows[:50]]
            messages=self.db.execute('SELECT turn_id,role,input_mode,content,sequence_no,created_at,expires_at '
                'FROM kini_private.conversation_messages WHERE account_id=? AND session_id=? '
                'AND sequence_no>? AND sequence_no<=? AND expires_at>CURRENT_TIMESTAMP ORDER BY sequence_no',
                (self.account,sid,after_revision*2,turns[-1]['revision']*2 if turns else after_revision*2)).fetchall()
        return {'session_id':sid,'session_request_key':nonce(session),'source_request_id':str(session['source_recommendation_id']) if session['source_recommendation_id'] else None,
            'revision':session['current_revision'],'status':session['status'],'turns':turns,
            'messages':[{**dict(m),'content':read_assistant(m['content'])[0] if m['role']=='assistant' else m['content']}
                        for m in messages],'has_more':len(rows)>50}

    def delete(self, sid):
        with self.db:
            session=self.session(sid,lock=True)
            sid=str(session['id'])
            row=self.db.execute("SELECT id FROM kini_private.conversation_turns WHERE account_id=? AND session_id=? "
                "AND action='confirm' AND execution_status='processing' AND created_at>CURRENT_TIMESTAMP-interval '2 minutes'",
                (self.account,sid)).fetchone()
            if row:
                raise ConversationError('execution_in_progress')
            self.db.execute('DELETE FROM kini_private.conversation_sessions WHERE account_id=? AND id=?',
                (self.account,sid))
        return {'deleted':True,'session_id':sid,'session_request_key':nonce(session)}
