"""Persistent mismatch list, deduplicated by exact file content; reads audio only."""
import csv
import hashlib
import json
import threading
import uuid
from pathlib import Path

from audio_identity import public_result, signature
from identity_review import IdentityReviewStore, apply_review, path_key
import identity_review

_LOCK=threading.RLock()


def file_sha256(path):
    before=signature(path)
    digest=hashlib.sha256()
    with Path(path).open('rb') as source:
        for chunk in iter(lambda:source.read(1024*1024),b''):digest.update(chunk)
    if signature(path)!=before:
        raise OSError('Файл изменился во время вычисления хеша.')
    return digest.hexdigest()


def mark_duplicates(tracks):
    seen=set()
    for track in tracks:
        track['identity_duplicate']=False
        row=public_result(track)
        if not (is_finding(row) or row['identity_dismissed']):continue
        digest=track.get('content_hash') or 'path:'+path_key(track['path'])
        group=(row['identity_dismissed'],digest)
        track['identity_duplicate']=group in seen
        seen.add(group)


def is_finding(row):
    return row['status']=='mismatch' or bool(row.get('identity_retained'))


def retain_completed_renames(tracks, directory):
    """Migrate verified past corrections without changing audio or exclusions."""
    by_path={path_key(track.get('path','')):track for track in tracks}
    for manifest in (Path(directory)/'identity_backups').glob('*/action.json'):
        try:
            action=json.loads(manifest.read_text(encoding='utf-8-sig'))
            track=by_path.get(path_key(action.get('destination','')))
            if action.get('status')!='applied' or not track or not action.get('destination_hash'):
                continue
            if track.get('content_hash')==action['destination_hash'] and track.get('identity',{}).get('signature')==track.get('file_signature'):
                track['identity']['identity_retained']=True
        except (OSError,ValueError,TypeError):
            continue


def restore_evidence(track,row):
    if row and not track.get('identity'):
        public_fields={'path','name','artist','title','album','tagged_artist','tagged_title','content_hash','identity_duplicate','identity_dismissed','cover_url'}
        track['identity']={key:value for key,value in row.items() if key not in public_fields}
        # Exact content has already been verified by the cached/current SHA-256.
        track['identity']['signature']=track.get('file_signature')


class IdentityFindingsStore:
    def __init__(self,path):self.path=Path(path)

    def read(self):
        return json.loads(self.path.read_text(encoding='utf-8-sig')) if self.path.exists() else {'version':1,'algorithm':'sha256','libraries':{}}

    def sync(self,payload,review_path):
        with identity_review._LOCK, _LOCK:
            data=self.read();before=json.dumps(data,sort_keys=True)
            library=payload.get('library',{});library_path=library.get('path','')
            entry=data['libraries'].setdefault(path_key(library_path),{'files':{},'items':{}})
            review=IdentityReviewStore(review_path);ignored=review.hidden(library_path)
            tracks=library.get('tracks',[]);hashes={};logs=[]
            root=Path(library_path).resolve()
            if (root/'Library').is_dir():root=root/'Library'
            for track in tracks:
                name=track.get('path','');key=path_key(name)
                cached=entry['files'].get(key,{})
                if not is_finding(public_result(track)) and key not in ignored and not cached and not track.get('content_hash'):
                    continue
                track['content_hash']=''
                try:
                    path=Path(name).resolve(strict=True)
                    relative=path.relative_to(root)
                    if not path.is_file() or (len(relative.parts)>1 and relative.parts[0].casefold() in {'quarantine','duplicates','trash','corrected'}):
                        raise OSError('Файл находится вне исходной библиотеки.')
                    sig=signature(path)
                    digest=cached.get('sha256') if cached.get('signature')==sig else None
                    if not digest:
                        digest=file_sha256(path)
                        logs.append([library_path,name,digest,'hashed'])
                    track['file_signature']=sig
                    track['content_hash']=digest;hashes[key]=digest
                    restore_evidence(track,entry['items'].get(digest,{}).get('row'))
                    entry['files'][key]={'path':name,'signature':sig,'sha256':digest}
                except (OSError,ValueError) as error:
                    entry['files'].pop(key,None)
                    logs.append([library_path,name,'','failed: '+str(error)])
            retain_completed_renames(tracks,self.path.parent)
            review.attach_hashes(library_path,hashes)
            apply_review(payload,review_path);mark_duplicates(tracks)
            items={}
            for track in tracks:
                row=public_result(track)
                if not (is_finding(row) or row['identity_dismissed']):continue
                digest=track.get('content_hash') or 'path:'+path_key(track['path'])
                item=items.setdefault(digest,{'sha256':track.get('content_hash',''),'paths':[],'row':{k:v for k,v in row.items() if k!='cover_url'}})
                item['paths'].append(track['path'])
            entry['items']=items
            self.path.parent.mkdir(parents=True,exist_ok=True)
            if logs:
                log=self.path.with_name('identity_hashes.csv');header=not log.exists()
                with log.open('a',newline='',encoding='utf-8-sig') as output:
                    writer=csv.writer(output)
                    if header:writer.writerow(['library','file','sha256','status'])
                    writer.writerows(logs)
                for _,name,digest,status in logs:print(f'Identity hash: {status}: {digest}: {name}',flush=True)
            if json.dumps(data,sort_keys=True)!=before:
                temporary=self.path.with_name(self.path.name+'.'+uuid.uuid4().hex+'.tmp')
                temporary.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
                temporary.replace(self.path)
            return payload


def apply_findings(payload,path):
    with _LOCK:
        data=IdentityFindingsStore(path).read()
    library=payload.get('library',{})
    entry=data.get('libraries',{}).get(path_key(library.get('path','')),{});
    files=entry.get('files',{})
    for track in library.get('tracks',[]):
        cached=files.get(path_key(track.get('path','')),{})
        track['content_hash']=cached.get('sha256','') if cached.get('signature')==track.get('file_signature') else ''
        if track['content_hash']:
            restore_evidence(track,entry.get('items',{}).get(track['content_hash'],{}).get('row'))
    apply_review(payload,Path(path).with_name('identity_review.json'))
    retain_completed_renames(library.get('tracks',[]),Path(path).parent)
    mark_duplicates(library.get('tracks',[]))
    return payload
