"""Validated audit scopes and reversible corrected copies for the report server."""
from __future__ import annotations

import csv
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from audio_identity import IdentityStore, VERSION, audit_file, identity_key, signature

STORAGE = {'quarantine','duplicates','trash','corrected'}
EXTENSIONS = {'.flac','.alac','.wav','.aiff','.aif','.mp3','.m4a','.aac','.ogg','.opus','.wma'}


def key(value):
    return str(value).replace('\\','/').rstrip('/').casefold()


def validate_scope(body, payload, library):
    scope = body.get('scope')
    files = [track.get('path','') for track in payload.get('library',{}).get('tracks',[])] if scope == 'library' else body.get('files')
    if scope not in {'single','filtered','library'} or not isinstance(files, list) or not files or any(not isinstance(p,str) or not p for p in files):
        raise RuntimeError('Укажите один файл, список файлов или всю библиотеку.')
    if scope == 'single' and len(files) != 1:
        raise RuntimeError('Для одной записи требуется ровно один файл.')
    root = Path(library).resolve(strict=True)
    content = root / 'Library' if (root/'Library').is_dir() else root
    allowed = {key(t.get('path','')):t for t in payload.get('library',{}).get('tracks',[])}
    validated = []
    seen = set()
    for value in files:
        track = allowed.get(key(value))
        if track is None:
            raise RuntimeError('Файл отсутствует в текущем отчёте: ' + value)
        try:
            path = Path(track['path']).resolve(strict=True)
            relative = path.relative_to(content)
        except (OSError, ValueError) as error:
            raise RuntimeError('Файл недоступен или находится вне библиотеки: ' + value) from error
        if not path.is_file() or path.suffix.lower() not in EXTENSIONS or (len(relative.parts)>1 and relative.parts[0].casefold() in STORAGE):
            raise RuntimeError('Этот файл нельзя проверять как исходную музыку: ' + value)
        if key(path) not in seen:
            validated.append((track,path)); seen.add(key(path))
    return validated


def run_audit(body, payload, library, store_path, *, checker=audit_file, shazam=None, progress=lambda event:None, cancelled=lambda:False):
    method = body.get('method','local')
    if method not in {'local','acoustid','combined'}:
        raise RuntimeError('Неизвестный способ проверки.')
    if method != 'local' and body.get('confirm') != 'ALLOW_IDENTITY_LOOKUP':
        raise RuntimeError('Нужно подтвердить отправку аудиоотпечатка в AcoustID и распознавание фрагментов Shazam.')
    validated = validate_scope(body, payload, library)
    store = IdentityStore(store_path)
    total, processed = len(validated), 0
    for track, path in validated:
        if cancelled():
            break
        progress({'stage':'identity','processed':processed,'total':total,'current':path.name})
        item = None if body.get('force') else store.cached(path, method)
        if item is None:
            try:
                item = checker(path, method, shazam=shazam, cancel=cancelled)
            except Exception as error:
                try:
                    sig = signature(path)
                except OSError:
                    sig = {}
                item = {'version':VERSION,'method':method,'signature':sig,'status':'uncertain',
                        'checked':False,'error':str(error),'reasons':['Не удалось проверить файл: '+str(error)]}
            store.put(str(path),item)
        item = store.get(path) or item
        track['identity'] = item
        try:
            track['file_signature'] = signature(path)
        except OSError:
            track['file_signature'] = {}
        track['identity_mismatch'] = bool(item.get('mismatch') and item.get('signature') == track['file_signature'])
        processed += 1
        print(f'Identity audit: {processed}/{total}: {item.get("status")}: {path}', flush=True)
        progress({'stage':'identity','processed':processed,'total':total,'current':path.name})
    # Local evidence is compared against all still-valid cached fingerprints, not just this batch.
    groups = {}
    tracks = payload.get('library',{}).get('tracks',[])
    for track in tracks:
        item = track.get('identity') or store.files.get(track.get('path',''), {})
        if item.get('version') != VERSION or item.get('signature') != track.get('file_signature') or not item.get('fingerprint'):
            continue
        groups.setdefault(item['fingerprint'], []).append((track,item))
    for group in groups.values():
        identities = {identity_key(i.get('metadata',{}).get('artist',''),i.get('metadata',{}).get('title','')) for _,i in group}
        if len(identities) < 2:
            continue
        for track, old in group:
            item = dict(old)
            note = 'Одинаковый аудиоотпечаток найден у файлов с разными исполнителями или названиями.'
            item['reasons'] = list(dict.fromkeys(item.get('reasons',[]) + [note]))
            if not item.get('checked'):
                item['status'] = 'uncertain'
            track['identity'] = item
            store.files[track['path']] = item
    store.save()
    return {'ok':True,'processed':processed,'total':total,'cancelled':bool(cancelled()),'reload':False}


def component(value):
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', str(value)).strip(' .')[:120]
    if not value:
        raise RuntimeError('Исполнитель, название и альбом должны быть заполнены.')
    if re.fullmatch(r'CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]',value,re.I):
        value = '_' + value
    return value


def correction_copy(body, payload, library, store_path):
    track, source = validate_scope({**body,'scope':'single'}, payload, library)[0]
    if body.get('mode','dry-run') not in {'dry-run','real'}:
        raise RuntimeError('Неизвестный режим обработки.')
    evidence = IdentityStore(store_path).get(source)
    if evidence.get('status') != 'mismatch' or not evidence.get('checked') or evidence.get('version') != VERSION or evidence.get('signature') != signature(source):
        raise RuntimeError('Нет актуального однозначного результата. Сначала проверьте файл по звуку.')
    values = {'artist':evidence.get('recognized_artist',''), 'title':evidence.get('recognized_title',''), 'album':str(body.get('album','')).strip()}
    old_meta = evidence.get('metadata',{})
    if old_meta.get('albumartist') and identity_key(old_meta['albumartist'],'')[0] == identity_key(old_meta.get('artist',''),'')[0]:
        values['albumartist'] = values['artist']
    if not all(values.values()):
        raise RuntimeError('Проверьте исполнителя, название и укажите альбом для исправленной копии.')
    root = Path(library).resolve()
    storage = root.parent if root.name.casefold() == 'library' else root
    target = storage / 'Corrected' / component(values['artist']) / component(values['album']) / (component(values['title']+' - '+values['artist'])+source.suffix.lower())
    base, index = target, 2
    while target.exists():
        target = base.with_name(f'{base.stem} ({index}){base.suffix}'); index += 1
    if not target.resolve().is_relative_to(storage):
        raise RuntimeError('Путь исправленной копии выходит за пределы хранилища.')
    plan = {'ok':True,'source':str(source),'destination':str(target),'old_tags':evidence.get('metadata',{}),'new_tags':values}
    if body.get('mode','dry-run') == 'dry-run':
        return plan
    if body.get('confirm') != 'CREATE_CORRECTED_COPY':
        raise RuntimeError('Создание исправленной копии требует подтверждения проверенных данных.')
    from beets.library import Item
    # Validate beets can read the source before creating anything.
    Item.from_path(str(source))
    if signature(source) != evidence['signature']:
        raise RuntimeError('Исходный файл изменился. Повторите проверку.')
    target.parent.mkdir(parents=True,exist_ok=True)
    if not target.parent.resolve().is_relative_to(storage):
        raise RuntimeError('Некорректная папка назначения.')
    actions = Path(store_path).parent/'identity_actions.csv'
    actions.parent.mkdir(parents=True,exist_ok=True)
    def log(status):
        header = not actions.exists() or actions.stat().st_size == 0
        with actions.open('a',newline='',encoding='utf-8') as handle:
            writer=csv.writer(handle)
            if header: writer.writerow(['timestamp','source','destination','status','old_tags','new_tags'])
            writer.writerow([datetime.now(timezone.utc).isoformat(),str(source),str(target),status,json.dumps(plan['old_tags'],ensure_ascii=False),json.dumps(values,ensure_ascii=False)])
        print(f'Identity corrected copy: {status}: {source} -> {target}',flush=True)
    log('planned')
    try:
        with source.open('rb') as original, target.open('xb') as copy:
            shutil.copyfileobj(original,copy)
        if signature(source) != evidence['signature']:
            raise RuntimeError('Исходный файл изменился при копировании; копия не подтверждена.')
        item=Item.from_path(str(target))
        for field,value in values.items():
            setattr(item,field,value)
        item.write()
        log('copied_and_tagged')
    except Exception:
        log('failed_copy_preserved')
        raise
    return {**plan,'message':'Исправленная копия сохранена. Оригинал не изменён.'}
