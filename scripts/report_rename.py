"""Rename one report-owned audio file, preserving evidence and persisted references."""
import csv
import io
import json
import os
import re
import uuid
from pathlib import Path

import identity_review
import report_user_state
from identity_service import validate_scope
from identity_review import path_key


def move_without_overwrite(source, destination):
    if os.name == 'nt':
        # Windows rename fails if the destination already exists.
        source.rename(destination)
    else:
        # Same-directory link creation is exclusive, including when another
        # process creates the destination after validation.
        os.link(source,destination)
        try:
            source.unlink()
        except OSError:
            destination.unlink()
            raise


def remap(value, source, destination):
    if isinstance(value,str):
        return str(destination) if path_key(value)==path_key(source) else value
    if isinstance(value,list):
        return [remap(item,source,destination) for item in value]
    if isinstance(value,dict):
        result={(path_key(destination) if key==path_key(source) else str(destination)) if path_key(key)==path_key(source) else key:remap(item,source,destination) for key,item in value.items()}
        if 'path' in value and path_key(value['path'])==path_key(source) and 'name' in value:
            result['name']=destination.name
        return result
    return value


def atomic_write(path, content):
    temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        temporary.write_bytes(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def rename_file(body, payload, report, library, json_paths, csv_paths, render, cover_url, log):
    if body.get('scope')!='single':
        raise RuntimeError('Переименование доступно только для одного файла.')
    track,source=validate_scope(body,payload,library)[0]
    if path_key(track['path'])!=path_key(source):
        raise RuntimeError('Переименование через ссылку на файл недоступно. Выберите исходный файл.')
    name=body.get('name')
    if (not isinstance(name,str) or not name or name!=name.strip() or len(name)>240
        or re.search(r'[<>:"/\\|?*\x00-\x1f]',name) or name.endswith('.')
        or re.match(r'^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)',name,re.I)):
        raise RuntimeError('Укажите допустимое имя файла без пути и запрещённых символов.')
    if Path(name).suffix.casefold()!=source.suffix.casefold():
        raise RuntimeError('Сохраните исходное расширение файла: '+source.suffix)
    destination=source.with_name(name)
    if destination.name==source.name:
        raise RuntimeError('Новое имя совпадает с текущим.')
    if destination.exists():
        raise RuntimeError('Файл с таким именем уже существует. Выберите другое имя.')
    mode=body.get('mode','dry-run')
    if mode not in {'dry-run','real'}:
        raise RuntimeError('Выберите режим проверки или применения изменений.')
    if mode=='real' and body.get('confirm')!='RENAME_IDENTITY_FILE':
        raise RuntimeError('Подтвердите переименование файла.')
    plan={'ok':True,'source':str(source),'destination':str(destination),'status':'planned','reload':False}
    if mode=='dry-run':
        log('rename',str(source),str(destination),'planned')
        print(f'File rename: planned: {source} -> {destination}',flush=True)
        return {**plan,'message':'Будет переименован файл: '+destination.name}

    # The report mutation lock is held by the caller. Also prevent concurrent
    # exclusion/player writes from restoring an old path during this transaction.
    with identity_review._LOCK, report_user_state._LOCK:
        paths=list(dict.fromkeys([report,*json_paths,*csv_paths]))
        snapshots={path:path.read_bytes() if path.exists() else None for path in paths}
        writes={}
        for path in json_paths:
            if snapshots[path] is None:continue
            data=json.loads(snapshots[path].decode('utf-8-sig'))
            updated=remap(data,source,destination)
            if path.name=='audio_identity.json':
                for name,evidence in updated.get('files',{}).items():
                    if path_key(name)==path_key(destination):
                        evidence['identity_retained']=True
                        for audit in evidence.get('audits',{}).values():audit['identity_retained']=True
            if updated!=data:
                if path.name=='player-library.json' and updated.get('playlists')!=data.get('playlists'):
                    updated['playlistsRevision']=data.get('playlistsRevision',0)+1
                writes[path]=json.dumps(updated,ensure_ascii=False,indent=2).encode('utf-8')
        for path in csv_paths:
            if snapshots[path] is None:continue
            reader=csv.DictReader(io.StringIO(snapshots[path].decode('utf-8-sig')))
            rows=[{key:remap(value,source,destination) for key,value in row.items()} for row in reader]
            output=io.StringIO(newline='');writer=csv.DictWriter(output,fieldnames=reader.fieldnames)
            writer.writeheader();writer.writerows(rows)
            writes[path]=output.getvalue().encode('utf-8-sig')
        updated_payload=remap(payload,source,destination)
        for item in updated_payload.get('library',{}).get('tracks',[]):
            if path_key(item.get('path',''))==path_key(destination):
                if item.get('identity'):item['identity']['identity_retained']=True
                if item.get('cover_url'):item['cover_url']=cover_url(str(destination))
        moved=False
        listening = report_user_state.ReportUserState(report.parent).listening
        try:
            with listening.rename_path(str(source), str(destination)):
                move_without_overwrite(source,destination);moved=True
                for path,content in writes.items():atomic_write(path,content)
                atomic_write(report,render(updated_payload).encode('utf-8'))
                log('rename',str(source),str(destination),'renamed')
                print(f'File rename: renamed: {source} -> {destination}',flush=True)
        except Exception:
            if moved:
                move_without_overwrite(destination,source)
                for path,content in snapshots.items():
                    if content is not None:atomic_write(path,content)
            raise
    return {**plan,'status':'renamed','reload':True,'message':'Файл переименован: '+destination.name}
