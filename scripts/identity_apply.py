"""Apply a saved recognition to one file through beets, with a full backup."""
import copy
import hashlib
import json
import shutil
import uuid
from pathlib import Path

from beets.library import Item
from audio_identity import IdentityStore, public_result, signature
from identity_findings import IdentityFindingsStore, file_sha256
from identity_service import component, validate_scope
from identity_review import path_key
from report_rename import atomic_write, move_without_overwrite
import identity_review
import report_user_state


def apply_recognized(body, server):
    """Server adapter supplies the current report paths and its existing writers."""
    if body.get('scope')!='single':raise RuntimeError('Выберите ровно один файл.')
    payload=server.read_payload()
    track,source=validate_scope(body,payload,Path(payload['library']['path']))[0]
    if path_key(track['path'])!=path_key(source):raise RuntimeError('Переименование через ссылку недоступно.')
    if source.stat().st_nlink>1:
        raise RuntimeError('У файла есть жёсткие ссылки. Для изменения тегов нужна отдельная копия файла.')
    evidence=track.get('identity') or {}
    row=public_result(track)
    if row['status']!='mismatch' or not row.get('checked') or not row.get('recognized_artist') or not row.get('recognized_title') or evidence.get('signature')!=signature(source):
        raise RuntimeError('Нет актуального распознанного исполнителя и названия. Повторите проверку библиотеки.')
    mode=body.get('mode','dry-run')
    if mode not in {'dry-run','real'}:raise RuntimeError('Выберите режим проверки или применения изменений.')
    item=Item.from_path(str(source))
    old_tags={'artist':item.artist,'title':item.title}
    new_tags={'artist':row['recognized_artist'].strip(),'title':row['recognized_title'].strip()}
    if not all(new_tags.values()):raise RuntimeError('Распознанные исполнитель и название должны быть заполнены.')
    name=component(new_tags['title']+' - '+new_tags['artist'])+source.suffix
    destination=source.with_name(name);base=destination;index=2
    while destination.exists() and path_key(destination)!=path_key(source):
        destination=base.with_name(f'{base.stem} ({index}){base.suffix}');index+=1
    source_hash=file_sha256(source)
    plan={'source':str(source),'destination':str(destination),'old_tags':old_tags,'new_tags':new_tags,'source_hash':source_hash}
    token=hashlib.sha256(json.dumps(plan,sort_keys=True,ensure_ascii=False).encode('utf-8')).hexdigest()
    if mode=='dry-run':
        server.append_file_action('recognized_apply',str(source),str(destination),'planned')
        print(f'Recognized apply: planned: {source} -> {destination}',flush=True)
        return {'ok':True,'status':'planned','plan_token':token,**plan}
    if body.get('confirm')!='APPLY_RECOGNIZED_IDENTITY' or body.get('plan_token')!=token:
        raise RuntimeError('Подтвердите актуальный план изменения тегов и имени файла.')

    with identity_review._LOCK, report_user_state._LOCK:
        directory=server.REPORT_HTML.parent
        paths=[server.REPORT_HTML,server.REPORT_CSV,server.REVIEW_CSV,server.FILE_ACTIONS_CSV,server.TAG_ACTIONS_CSV,
               server.AUDIO_IDENTITY_JSON,server.AUDIO_IDENTITY_JSON.with_suffix('.csv'),
               *[directory/name for name in ['identity_findings.json','identity_hashes.csv','identity_review.json','player-library.json','player-session.json']]]
        snapshots={path:path.read_bytes() if path.exists() else None for path in paths}
        backup_directory=directory/'identity_backups'/uuid.uuid4().hex
        backup_directory.mkdir(parents=True)
        backup=backup_directory/('original'+source.suffix)
        shutil.copy2(source,backup)
        if file_sha256(backup)!=source_hash or signature(source)!=evidence['signature']:
            raise RuntimeError('Файл изменился при подготовке резервной копии. Повторите план.')
        if source.stat().st_nlink>1:
            raise RuntimeError('У файла появились жёсткие ссылки. Изменение отменено.')
        archived=backup_directory/'reports';archived.mkdir()
        for path,content in snapshots.items():
            if content is not None:(archived/path.name).write_bytes(content)
        manifest=backup_directory/'action.json'
        action={'version':1,**plan,'backup':str(backup),'status':'prepared'}
        atomic_write(manifest,json.dumps(action,ensure_ascii=False,indent=2).encode('utf-8'))
        moved=False
        try:
            # beets writes the edited fields while preserving the other media fields.
            item.artist=new_tags['artist'];item.title=new_tags['title'];item.write()
            verified=Item.from_path(str(source))
            if verified.artist!=new_tags['artist'] or verified.title!=new_tags['title']:
                raise RuntimeError('Не удалось подтвердить запись тегов.')
            if path_key(destination)!=path_key(source):
                server.rename_identity_file({'scope':'single','files':[str(source)],'name':destination.name,'mode':'real','confirm':'RENAME_IDENTITY_FILE'})
                moved=True
            updated=server.read_payload()
            corrected=copy.deepcopy(track)
            corrected.update(path=str(destination),name=destination.name,folder=str(destination.parent),file_signature=signature(destination))
            if corrected.get('cover_url'):corrected['cover_url']=server.cover_api_url(str(destination))
            corrected['tags']=[tag for tag in corrected.get('tags',[]) if tag.get('kind') not in new_tags]
            for field,label in [('artist','исполнитель'),('title','название')]:
                corrected['tags'].append(server.make_display_tag(label,new_tags[field],field))
            current=copy.deepcopy(evidence)
            current.update(signature=signature(destination),status='match',mismatch=False,identity_retained=True,reasons=[],metadata={**current.get('metadata',{}),**new_tags},tagged_artist=new_tags['artist'],tagged_title=new_tags['title'])
            current.pop('error',None);current.pop('audits',None)
            corrected['identity']=current;corrected['identity_mismatch']=False
            corrected['content_hash']=file_sha256(destination)
            store=IdentityStore(server.AUDIO_IDENTITY_JSON);store.put(str(destination),current)
            updated['library']['tracks']=[corrected if path_key(t['path'])==path_key(destination) else t for t in updated['library']['tracks']]
            IdentityFindingsStore(directory/'identity_findings.json').sync(updated,directory/'identity_review.json')
            atomic_write(server.REPORT_HTML,server.render_html(updated).encode('utf-8'))
            server.append_tag_action(str(source),str(destination),old_tags,new_tags,'applied_recognized')
            server.append_file_action('recognized_apply',str(source),str(destination),'applied')
            action.update(status='applied',destination_hash=file_sha256(destination))
            atomic_write(manifest,json.dumps(action,ensure_ascii=False,indent=2).encode('utf-8'))
            server._REPORT_CACHE.clear();server._AUDIO_PATH_CACHE.clear()
            print(f'Recognized apply: applied: {source} -> {destination}',flush=True)
            return {'ok':True,'status':'applied','reload':True,'backup':str(backup),**plan}
        except Exception:
            if moved:move_without_overwrite(destination,source)
            shutil.copy2(backup,source)
            for path,content in snapshots.items():
                if content is None:path.unlink(missing_ok=True)
                else:atomic_write(path,content)
            action['status']='rolled_back'
            atomic_write(manifest,json.dumps(action,ensure_ascii=False,indent=2).encode('utf-8'))
            server.append_file_action('recognized_apply',str(source),str(destination),'rolled_back')
            server._REPORT_CACHE.clear();server._AUDIO_PATH_CACHE.clear()
            print(f'Recognized apply: rolled back: {source}',flush=True)
            raise
