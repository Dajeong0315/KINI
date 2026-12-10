"""Private-data preview, explicit confirmation and optional journal restoration."""
from flask import jsonify
from .lg_kini_api import api, scoped, payload, signer, COOKIE
from . import private_deletion as service


@api.errorhandler(service.DeletionError)
def deletion_error(error):
    notices={
        'deletion_permission_required':'현재 DB 권한에서는 삭제할 수 없어 아무것도 변경하지 않았어요.',
        'deletion_target_not_found':'삭제 대상을 찾지 못했어요. 목록을 다시 확인해 주세요.',
        'deletion_confirmation_expired':'삭제 확인 시간이 지났어요. 범위를 다시 확인해 주세요.',
        'deletion_target_changed':'기록이 바뀌었어요. 삭제 범위를 다시 확인해 주세요.',
        'deletion_password_invalid':'현재 비밀번호를 확인해 주세요.',
        'deleted_record_cannot_be_replayed':'삭제된 기록의 이전 저장 요청은 다시 실행할 수 없어요.',
    }
    response=jsonify(error=notices.get(error.code,'처리 상태가 바뀌었어요. 다시 확인해 주세요.'),code=error.code)
    response.headers['Cache-Control']='no-store'
    return response,error.status


def guarded(operation):
    try: return operation()
    except Exception as error:
        # A permission, RLS or FK rejection rolls back the enclosing transaction.
        # Never claim a partially deleted household or fall back to a superuser.
        if getattr(error,'sqlstate',None) in {'42501','23503','23514','40001','40P01'}:
            raise service.DeletionError('deletion_permission_required',503) from None
        raise


@api.post('/api/private-data/deletion-preview')
@scoped
def deletion_preview(repo,account):
    data=payload()
    if set(data)-{'kind','target_id','member_id'}: raise ValueError()
    def run():
        with repo.db:
            from .lg_kini_cooking import lock_account
            lock_account(repo)
            return jsonify(service.preview(repo,account,data['kind'],data['target_id'],data.get('member_id'),signer()))
    return guarded(run)


@api.post('/api/private-data/delete')
@scoped
def deletion_confirm(repo,account):
    result=guarded(lambda:service.confirm(repo,account,payload(),signer()))
    response=jsonify(result)
    if result['kind']=='account': response.delete_cookie(COOKIE,path='/api/auth')
    return response


@api.get('/api/inventory/restoration-offers')
@scoped
def restoration_offers(repo,account):
    return guarded(lambda:jsonify(offers=service.restoration_offers(repo)))


@api.post('/api/inventory/restoration-offers/<uuid:cooking_id>')
@scoped
def restoration_respond(repo,account,cooking_id):
    return guarded(lambda:jsonify(service.respond_restoration(repo,cooking_id,payload())))
