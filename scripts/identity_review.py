"""Persistent, reversible decisions about identity findings; never touches audio."""

import csv
import json
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from audio_identity import artist_key, normalized

_LOCK=threading.RLock()
_VERSIONS=re.compile(r'\b(?:remaster(?:ed)?|remix|mix|edit|version|live|acoustic|instrumental|karaoke|clean|explicit|ремикс|концерт\w*)\b',re.I)


def path_key(value):
    text=str(value).replace('\\','/').rstrip('/')
    return text.casefold() if '\\' in str(value) or re.match(r'^[a-z]:',text,re.I) else text


def base_title(value):
    text=str(value or '').strip()
    while text:
        suffix=re.search(r'\s*[\[(]([^()\[\]]+)[\])]\s*$',text)
        if suffix:
            start,version=suffix.start(),suffix.group(1)
        else:
            separators=list(re.finditer(r'\s+[-–—]\s+',text))
            if not separators:break
            start,version=separators[-1].start(),text[separators[-1].end():]
        if not (_VERSIONS.search(version) or normalized(version) in {'original','radio','extended'}):
            break
        text=text[:start].strip()
    return normalized(text)


def artist_candidates(rows, anchor):
    artist=artist_key(anchor.get('tagged_artist') or anchor.get('artist',''))
    if not artist:
        return []
    return [row for row in rows if not row.get('identity_dismissed')
            and artist_key(row.get('tagged_artist') or row.get('artist',''))==artist
            and artist_key(row.get('recognized_artist',''))==artist
            and base_title(row.get('tagged_title',''))
            and base_title(row.get('tagged_title',''))==base_title(row.get('recognized_title',''))]


class IdentityReviewStore:
    def __init__(self,path):
        self.path=Path(path)

    def read(self):
        with _LOCK:
            if not self.path.exists():
                return {'version':1,'libraries':{}}
            return json.loads(self.path.read_text(encoding='utf-8-sig'))

    def hidden(self,library):
        return self.read().get('libraries',{}).get(path_key(library),{}).get('files',{})

    def save(self,data):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        temporary=self.path.with_name(self.path.name+'.'+uuid.uuid4().hex+'.tmp')
        temporary.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
        temporary.replace(self.path)

    def attach_hashes(self,library,hashes):
        with _LOCK:
            data=self.read();changed=False
            files=data.get('libraries',{}).get(path_key(library),{}).get('files',{})
            for path,record in files.items():
                digest=hashes.get(path)
                if digest and not record.get('content_hash'):
                    record['content_hash']=digest;changed=True
            if changed:self.save(data)

    def change(self,library,rows,files,hidden,scope):
        if not isinstance(files,list) or not files or any(not isinstance(p,str) or not p for p in files):
            raise RuntimeError('Укажите записи из текущей библиотеки.')
        allowed={path_key(row['path']):row for row in rows}
        requested=list(dict.fromkeys(path_key(path) for path in files))
        if any(path not in allowed for path in requested):
            raise RuntimeError('Запись отсутствует в текущей библиотеке.')
        with _LOCK:
            data=self.read()
            entry=data.setdefault('libraries',{}).setdefault(path_key(library),{'files':{}})
            timestamp=datetime.now(timezone.utc).isoformat()
            changed=[]
            for path in requested:
                row=allowed[path]
                if hidden:
                    if path in entry['files']:
                        continue
                    entry['files'][path]={'path':row['path'],'artist':row.get('artist',''),'title':row.get('title',''),'hidden_at':timestamp,'content_hash':row.get('content_hash','')}
                else:
                    digest=row.get('content_hash')
                    matches=[key for key,record in entry['files'].items() if key==path or (digest and record.get('content_hash')==digest)]
                    if not matches:
                        continue
                    for match in matches:del entry['files'][match]
                changed.append(row['path'])
            self.save(data)
            log=self.path.with_name('identity_review_actions.csv')
            new=not log.exists()
            with log.open('a',encoding='utf-8-sig',newline='') as output:
                writer=csv.DictWriter(output,fieldnames=['time','library','action','scope','file'])
                if new:writer.writeheader()
                for path in changed:writer.writerow({'time':timestamp,'library':library,'action':'hide' if hidden else 'restore','scope':scope,'file':path})
            print(f'Identity review: {"hide" if hidden else "restore"}: {len(changed)}',flush=True)
            return changed


def apply_review(payload,path):
    library=payload.get('library',{})
    ignored=IdentityReviewStore(path).hidden(library.get('path',''))
    hashes={record['content_hash'] for record in ignored.values() if record.get('content_hash')}
    for track in library.get('tracks',[]):
        record=ignored.get(path_key(track.get('path','')))
        digest=track.get('content_hash')
        by_path=record is not None and (not record.get('content_hash') or not digest or digest==record['content_hash'])
        track['identity_dismissed']=bool(by_path or (digest and digest in hashes))
    return payload
