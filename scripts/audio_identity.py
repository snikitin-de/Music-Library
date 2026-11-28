"""Read-only evidence and conservative classification of music identity."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import time
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath

VERSION = 2
MIN_SCORE = .90
STATUS_LABELS = {'unchecked':'Не проверено', 'match':'Совпадает', 'mismatch':'Вероятное несоответствие',
                 'uncertain':'Спорный результат', 'not_found':'Не распознано'}
VERSION_WORDS = r'live|remaster\w*|remix|mix|edit|version|acoustic|instrumental|karaoke|clean|explicit|концерт\w*|ремикс'


def normalized(value):
    value = unicodedata.normalize('NFKD', str(value or '').casefold().replace('ё', 'е'))
    value = ''.join(c for c in value if not unicodedata.combining(c))
    return ' '.join(re.sub(r'[^\w]+', ' ', value).split())


def artist_key(value):
    return tuple(sorted(normalized(part) for part in re.split(r'\s+(?:feat\.?|ft\.?|with|and|x)\s+|[,;&]', str(value), flags=re.I) if normalized(part)))


def identity_key(artist, title):
    return artist_key(artist), normalized(title)


def signature(path):
    stat = Path(path).stat()
    return {'size':stat.st_size, 'mtime_ns':stat.st_mtime_ns}


def metadata(path):
    from beets.library import Item
    item = Item.from_path(str(path))
    return {'artist':item.artist, 'title':item.title, 'album':item.album, 'albumartist':item.albumartist,
            'filename':Path(path).name, 'duration':float(item.length or 0)}


def local_issues(meta):
    artist, title = meta.get('artist', ''), meta.get('title', '')
    if not artist or not title:
        return ['В тегах отсутствует исполнитель или название.']
    stem = PureWindowsPath(str(meta.get('filename', ''))).stem
    if normalized(stem) in {normalized(f'{title} {artist}'), normalized(f'{artist} {title}')}:
        return []
    stem = re.sub(r'^\d+[.\s_-]+', '', stem)
    parts = re.split(r'\s+[–—-]\s+', stem)
    if len(parts) < 2:
        return []
    a, t = normalized(artist), normalized(title)
    if normalized(stem) in {normalized(f'{title} {artist}'), normalized(f'{artist} {title}')}:
        return []
    if normalized(stem) == t or (a in normalized(stem) and t in normalized(stem)):
        return []
    return ['Имя файла не согласуется с исполнителем и названием в тегах; требуется проверка.']


def acoustid_candidate(response):
    if not isinstance(response,dict) or response.get('status','ok') != 'ok':
        error = response.get('error',{}) if isinstance(response,dict) else {}
        return {'status':'error','error':'Ошибка AcoustID: '+str(error.get('message','Некорректный ответ сервиса.') if isinstance(error,dict) else error)}
    results = response.get('results', [])
    if not results:
        return {'status':'not_found'}
    best = max(float(r.get('score', 0) or 0) for r in results)
    candidates = {}
    for result in results:
        if float(result.get('score', 0) or 0) < best - .03:
            continue
        for recording in result.get('recordings', []) or []:
            artist = ', '.join(a['name'] for a in recording.get('artists', []) if a.get('name'))
            title = str(recording.get('title', '') or '')
            if artist and title:
                identity = identity_key(artist, title)
                score = float(result.get('score',0) or 0)
                if score >= candidates.get(identity,{}).get('score',0):
                    candidates[identity] = {'artist':artist, 'title':title, 'score':score, 'recording_id':recording.get('id', '')}
    if len(candidates) != 1:
        return {'status':'ambiguous', 'score':best, 'candidates':list(candidates.values())}
    return {'status':'found', 'score':best, **next(iter(candidates.values()))}


def classify(meta, acoustid=None, segments=None):
    result = {'status':'unchecked', 'checked':False, 'mismatch':False, 'reasons':local_issues(meta),
              'tagged_artist':meta.get('artist',''), 'tagged_title':meta.get('title','')}
    if acoustid is None and segments is None:
        if result['reasons']:
            result.update(status='uncertain', source='Локальная проверка')
        return result
    result['checked'] = True
    result['acoustid'] = acoustid
    result['segments'] = segments or []
    found = acoustid or {}
    good = bool(found.get('artist') and found.get('title') and float(found.get('score',0) or 0) >= MIN_SCORE)
    successful = [s for s in segments or [] if s.get('artist') and s.get('title')]
    keys = {identity_key(s['artist'],s['title']) for s in successful}
    if len(keys) > 1 or (good and keys and identity_key(found['artist'],found['title']) not in keys):
        result.update(status='uncertain', reasons=result['reasons'] + ['Фрагменты или сервисы распознаны по-разному. Возможны склейка, версия или ошибка распознавания.'])
        return result
    if not good and len(successful) >= 2 and len(keys) == 1:
        found = successful[0]
        good = True
        result['source'] = 'Shazam'
    elif good:
        result['source'] = 'AcoustID + Shazam' if len(successful) >= 2 else 'AcoustID'
    if not good:
        if found.get('status') == 'error' and not successful:
            result['checked'] = False
        status = 'not_found' if found.get('status') == 'not_found' and not successful and not any(s.get('error') for s in segments or []) else 'uncertain'
        reason = found.get('error') or ('Запись не найдена. Это не означает ошибку в названии.' if status == 'not_found' else 'Недостаточно однозначных результатов для сравнения.')
        result.update(status=status, reasons=result['reasons'] + [reason])
        return result
    result.update(recognized_artist=found['artist'], recognized_title=found['title'], score=found.get('score'), recording_id=found.get('recording_id',''))
    old = identity_key(meta.get('artist',''), meta.get('title',''))
    new = identity_key(found['artist'], found['title'])
    if not all((meta.get('artist'),meta.get('title'))):
        result.update(status='uncertain', reasons=result['reasons'] + ['Распознано аудио, но текущие теги неполные.'])
    elif old == new:
        result['status'] = 'uncertain' if result['reasons'] else 'match'
    elif old[1] == new[1] or re.search(VERSION_WORDS, meta.get('title','') + ' ' + found['title'], re.I):
        result.update(status='uncertain', reasons=result['reasons'] + ['Возможны кавер или другая версия записи; проверьте вручную.'])
    else:
        result.update(status='mismatch', mismatch=True, reasons=result['reasons'] + ['Распознанные исполнитель или название отличаются от тегов.'])
    return result


def fingerprint(path):
    import acoustid
    duration, value = acoustid.fingerprint_file(str(path), force_fpcalc=True)
    raw = value.encode('ascii') if isinstance(value, str) else value
    return duration, value, hashlib.sha256(raw).hexdigest()


def audit_file(path, method, *, shazam=None, cancel=lambda:False, api_key=None):
    import acoustid
    before = signature(path)
    meta = metadata(path)
    result = classify(meta)
    try:
        duration, fp, digest = fingerprint(path)
        result['fingerprint'] = digest
        if method != 'local' and not cancel():
            try:
                response = acoustid.lookup(api_key or os.environ.get('ACOUSTID_API_KEY', '1vOwZtEn'), fp, duration, meta=['recordings'], timeout=30)
                found = acoustid_candidate(response)
            except Exception as error:
                found = {'status':'error', 'error':str(error)}
            time.sleep(.35)  # AcoustID permits at most three requests per second.
            result = {**result, **classify(meta, found)}
            if method == 'combined' and result['status'] != 'match' and not cancel():
                try:
                    segments = shazam(path) if shazam else [{'error':'Shazam недоступен.'}]
                except Exception as error:
                    segments = [{'error':str(error)}]
                result = {**result, **classify(meta, found, segments)}
    except Exception as error:
        result['reasons'].append('Не удалось вычислить отпечаток: ' + str(error))
        result['error'] = str(error)
    result.update(signature=before, method=method, version=VERSION, metadata=meta,
                  checked_at=datetime.now(timezone.utc).isoformat())
    if cancel():
        result.update(status='unchecked', checked=False, mismatch=False, cancelled=True)
    if signature(path) != before:
        result.update(status='unchecked', checked=False, mismatch=False, error='Файл изменился во время проверки.')
        result.pop('signature', None)
    return result


class IdentityStore:
    def __init__(self, path):
        self.path = Path(path)
        self.files = {}
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding='utf-8-sig'))
            self.files = data.get('files', {})

    def get(self, path):
        wanted = os.path.normcase(os.path.normpath(str(path)))
        return next((value for name,value in self.files.items() if os.path.normcase(os.path.normpath(name)) == wanted), {})

    def cached(self, path, method):
        entry = self.get(path)
        item = entry.get('audits',{}).get(method) or entry
        provider_error = (item.get('acoustid') or {}).get('error') or any(s.get('error') for s in item.get('segments',[]))
        if item.get('version') == VERSION and item.get('signature') == signature(path) and item.get('method') == method and not item.get('error') and not provider_error and not item.get('cancelled'):
            return item
        return None

    def put(self, path, value):
        previous = self.get(path)
        if previous.get('identity_retained') and previous.get('signature') == value.get('signature'):
            value = {**value, 'identity_retained': True}
        audits = {method:item for method,item in previous.get('audits',{}).items() if item.get('signature') == value.get('signature')}
        if previous.get('method') and previous.get('signature') == value.get('signature'):
            audits.setdefault(previous['method'],{k:v for k,v in previous.items() if k != 'audits'})
        if value.get('method'):
            audits[value['method']] = {k:v for k,v in value.items() if k != 'audits'}
        strongest = max(audits.values(), key=lambda item:(bool(item.get('checked')),{'local':0,'acoustid':1,'combined':2}.get(item.get('method'),-1))) if audits else value
        selected = {**strongest, 'audits':audits}
        if value.get('identity_retained'):
            selected['identity_retained'] = True
        if value.get('method') == 'local':
            selected['reasons'] = list(dict.fromkeys(selected.get('reasons',[]) + value.get('reasons',[])))
            if selected.get('status') == 'match' and value.get('reasons'):
                selected['status'] = 'uncertain'
        existing = next((name for name in self.files if os.path.normcase(os.path.normpath(name)) == os.path.normcase(os.path.normpath(str(path)))),None)
        if existing and existing != str(path):
            del self.files[existing]
        self.files[str(path)] = selected
        self.save()

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(self.path.name + '.' + uuid.uuid4().hex + '.tmp')
        temp.write_text(json.dumps({'version':VERSION,'files':self.files}, ensure_ascii=False, indent=2), encoding='utf-8')
        temp.replace(self.path)
        csv_path = self.path.with_suffix('.csv')
        temp_csv = csv_path.with_name(csv_path.name + '.' + uuid.uuid4().hex + '.tmp')
        with temp_csv.open('w', newline='', encoding='utf-8-sig') as handle:
            fields = ['file','status','checked','tagged_artist','tagged_title','recognized_artist','recognized_title','source','score','checked_at','reasons']
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            for path, item in self.files.items():
                writer.writerow({key: str(path) if key == 'file' else ' | '.join(item.get('reasons', [])) if key == 'reasons' else item.get(key,'') for key in fields})
        temp_csv.replace(csv_path)


def public_error(value):
    text=str(value or '')
    if 'ModuleNotFoundError' in text or 'No module named' in text or 'В окружении Shazam отсутствует модуль' in text:
        match=re.search(r"No module named ['\"]([^'\"]+)",text) or re.search(r'отсутствует модуль ([^.]+)',text)
        return 'Предыдущая проверка Shazam не выполнена: отсутствовал модуль '+(match.group(1) if match else 'зависимостей')+'. Повторите проверку файла.'
    if 'Traceback (most recent call last)' in text:
        return 'Не удалось выполнить распознавание Shazam. Повторите проверку файла.'
    if 'error reading <super:' in text:
        return 'Не удалось прочитать метаданные аудиофайла.'
    return text


def public_result(track):
    evidence = dict(track.get('identity') or {})
    sig = track.get('file_signature')
    if not sig or evidence.get('signature') != sig or evidence.get('version') != VERSION:
        evidence = {'status':'unchecked','checked':False,'reasons':['Проверка отсутствует или устарела.']}
    if evidence.get('error'):
        evidence['error']=public_error(evidence['error'])
    evidence['reasons']=[public_error(reason) for reason in evidence.get('reasons',[])]
    evidence['segments']=[{**segment,**({'error':public_error(segment['error'])} if segment.get('error') else {})} for segment in evidence.get('segments',[])]
    meta = evidence.get('metadata') or {}
    for name in ('artist','title','album'):
        values = [t.get('value','') for t in track.get('tags',[]) if t.get('kind') == name]
        if values and name not in meta:
            meta = {**meta, name:values[0]}
    return {**evidence, 'path':track.get('path',''), 'name':track.get('name',''),
            'identity_dismissed':bool(track.get('identity_dismissed')),
            'identity_duplicate':bool(track.get('identity_duplicate')),
            'content_hash':track.get('content_hash',''),
            'cover_url':track.get('cover_data_uri') or track.get('cover_url') or '',
            'tagged_artist':meta.get('artist',''), 'tagged_title':meta.get('title',''),
            'artist':meta.get('artist',''), 'title':meta.get('title') or track.get('name',''),
            'album':meta.get('album',''), 'status':evidence.get('status') if evidence.get('status') in STATUS_LABELS else 'unchecked'}
