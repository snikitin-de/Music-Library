"""Per-library report preferences, persisted independently of generated HTML."""
import json
import threading
import uuid
from pathlib import Path

from identity_review import path_key

_LOCK = threading.RLock()
CHOICES = {'processing_mode': ('dry-run', 'real'), 'identity_method': ('local', 'acoustid', 'combined')}


class ReportPreferences:
    def __init__(self, directory):
        self.path = Path(directory) / 'preferences.json'

    def read(self, library):
        with _LOCK:
            data = json.loads(self.path.read_text(encoding='utf-8-sig')) if self.path.exists() else {}
            return dict(data.get('libraries', {}).get(path_key(library), {}))

    def update(self, library, changes):
        if not isinstance(changes, dict) or any(key not in {*CHOICES, 'show_hidden'} for key in changes):
            raise RuntimeError('Неизвестная настройка отчёта.')
        for key, value in changes.items():
            if (key == 'show_hidden' and type(value) is not bool) or (key in CHOICES and value not in CHOICES[key]):
                raise RuntimeError('Некорректное значение настройки.')
        with _LOCK:
            data = json.loads(self.path.read_text(encoding='utf-8-sig')) if self.path.exists() else {'version': 1, 'libraries': {}}
            saved = data.setdefault('libraries', {}).setdefault(path_key(library), {})
            saved.update(changes)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(self.path.name + '.' + uuid.uuid4().hex + '.tmp')
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
            temporary.replace(self.path)
            return dict(saved)


PREFERENCES_JS = r'''
class ReportPreferences {
  constructor(libraryKey) {
    this.key='music-report-preferences:'+libraryKey;
    this.values={processing_mode:'dry-run',identity_method:'local',show_hidden:false};
    this.listeners=[];this.dirty=new Set();this.pending={};this.queue=Promise.resolve();
    try {
      const cached=JSON.parse(localStorage.getItem(this.key)||'{}');
      const legacy=localStorage.getItem('music-report-identity-method:'+libraryKey);
      if(!cached.identity_method && legacy)cached.identity_method=legacy;
      for(const [key,value] of Object.entries(cached))if(this.valid(key,value))this.values[key]=value;
    }catch{}
    try {
      for(const [key,value] of Object.entries(JSON.parse(localStorage.getItem(this.key+':pending')||'{}'))) {
        if(this.valid(key,value)){this.pending[key]=value;this.values[key]=value;this.dirty.add(key);}
      }
    }catch{}
  }
  valid(key,value) {
    return key==='processing_mode'?['dry-run','real'].includes(value):key==='identity_method'?['local','acoustid','combined'].includes(value):key==='show_hidden' && typeof value==='boolean';
  }
  get(key) {return this.values[key];}
  publish() {
    this.cache();
    for(const listener of this.listeners)listener(this.values);
  }
  cache() {
    try{localStorage.setItem(this.key,JSON.stringify(this.values));localStorage.setItem(this.key+':pending',JSON.stringify(this.pending));}catch{}
  }
  subscribe(listener) {this.listeners.push(listener);listener(this.values);}
  set(key,value) {
    if(!this.valid(key,value))return;
    this.dirty.add(key);this.pending[key]=value;this.values[key]=value;this.publish();
    this.save({[key]:value});
  }
  async request(changes) {
    const response=await fetch('/api/preferences',changes?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(changes)}:{});
    const result=await response.json();
    if(!response.ok || !result.ok)throw new Error(result.error||'Не удалось сохранить настройки.');
    return result.preferences;
  }
  save(changes) {
    if(!['http:','https:'].includes(location.protocol))return;
    this.queue=this.queue.then(async()=>{
      await this.request(changes);
      for(const [key,value] of Object.entries(changes))if(this.pending[key]===value)delete this.pending[key];
      this.cache();
    }).catch(()=>ReportNotifications.show('Не удалось сохранить настройки на сервере. Изменения сохранены в этом браузере.'));
  }
  async load() {
    if(!['http:','https:'].includes(location.protocol))return;
    try {
      const saved=await this.request();
      for(const [key,value] of Object.entries(saved))if(!this.dirty.has(key) && this.valid(key,value))this.values[key]=value;
      this.publish();
      if(Object.keys(this.pending).length)this.save({...this.pending});
      const missing=Object.fromEntries(Object.entries(this.values).filter(([key])=>!(key in saved) && !this.dirty.has(key)));
      if(Object.keys(missing).length)this.save(missing);
    }catch{ReportNotifications.show('Не удалось загрузить настройки с сервера. Используются настройки этого браузера.');}
  }
}
'''
