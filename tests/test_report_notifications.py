import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from report_notifications import REPORT_NOTIFICATIONS_CSS, REPORT_NOTIFICATIONS_JS


class ReportNotificationsTests(unittest.TestCase):
    def test_details_use_common_dialog_and_do_not_leak_into_next_notice(self):
        self.run_notification_script(r'''
const dialogs=[];globalThis.ReportDialog={confirm:(text,options)=>dialogs.push({text,options})};
ReportNotifications.show('Не удалось завершить удаление.',{details:'Техническая причина\nФайл: Track.flac'});
const details=status.children.find(node=>node.textContent==='Подробнее');assert.ok(details);assert.equal(details.hidden,false);
assert.equal(message.textContent,'Не удалось завершить удаление.');details.dispatchEvent(new Event('click'));
assert.equal(dialogs.length,1);assert.equal(dialogs[0].text,'Техническая причина\nФайл: Track.flac');assert.equal(dialogs[0].options.confirmText,'Понятно');
ReportNotifications.show('Готово');assert.equal(details.hidden,true);details.dispatchEvent(new Event('click'));assert.equal(dialogs.length,1);
''')

    def run_notification_script(self, body):
        setup = r'''
const assert = require('node:assert/strict');
class Element extends EventTarget {
  constructor() {
    super();this.hidden=true;this.textContent='';this.attributes={};this.children=[];
    this.classList={add:name=>this.className=name};
  }
  setAttribute(name,value) { this.attributes[name]=value; }
  append(child) { this.children.push(child); }
  contains(child) { return child === this || this.children.includes(child); }
}
const status = new Element(), message = new Element(), undo = new Element();
const ids = {playlistStatus:status, playlistStatusMessage:message, restorePlaylist:undo};
globalThis.document = {getElementById:id=>ids[id], createElement:()=>new Element()};
let nextTimer = 1;
const timers = new Map(), cancelled = [];
globalThis.setTimeout = (callback, duration) => {const id=nextTimer++;timers.set(id,{callback,duration});return id;};
globalThis.clearTimeout = id => {if(timers.has(id))cancelled.push(timers.get(id).callback);timers.delete(id);};
function expire() {const entries=[...timers.values()];timers.clear();entries.forEach(timer=>timer.callback());}
''' + REPORT_NOTIFICATIONS_JS + body
        result = subprocess.run(['node', '-'], input=setup, text=True, encoding='utf-8', capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_one_live_region_text_safety_and_consistent_timeout(self):
        self.run_notification_script(r'''
assert.equal(ReportNotifications.show('<img src=x onerror=fail()>'),true);
assert.equal(message.textContent,'<img src=x onerror=fail()>');
assert.equal(message.attributes.role,'status');assert.equal(message.attributes['aria-live'],'polite');
assert.equal(message.attributes['aria-atomic'],'true');assert.equal(status.hidden,false);
assert.equal(undo.hidden,true);assert.equal(timers.size,1);assert.equal([...timers.values()][0].duration,5000);
assert.equal(status.children.length,1);assert.equal(status.children[0].attributes['aria-label'],'Закрыть уведомление');
ReportNotifications.show('Следующее');assert.equal(status.children.length,1);
cancelled.forEach(callback=>callback());assert.equal(status.hidden,false);
assert.equal(timers.size,1);expire();assert.equal(status.hidden,true);
assert.equal(message.textContent,'');
''')

    def test_persistent_boolean_undo_keeps_existing_playlist_handler(self):
        self.run_notification_script(r'''
let restored=0;undo.addEventListener('click',()=>{restored++;ReportNotifications.show('Восстановлен');});
ReportNotifications.show('Удалён',{undo:true});assert.equal(undo.hidden,false);assert.equal(timers.size,0);
undo.dispatchEvent(new Event('click'));assert.equal(restored,1);assert.equal(undo.hidden,true);
assert.equal(message.textContent,'Восстановлен');assert.equal(timers.size,1);
ReportNotifications.show('Снова удалён',{undo:true});assert.equal(timers.size,0);
cancelled.forEach(callback=>callback());assert.equal(status.hidden,false);
ReportNotifications.hide();assert.equal(undo.hidden,true);assert.equal(status.hidden,true);
''')

    def test_callback_undo_close_and_empty_notifications(self):
        self.run_notification_script(r'''
let calls=0,playlistCalls=0;
ReportNotifications.show('Отменить действие',{undo:()=>calls++});
undo.addEventListener('click',()=>playlistCalls++);
undo.dispatchEvent(new Event('click'));assert.equal(calls,1);assert.equal(playlistCalls,0);
assert.equal(status.hidden,true);
ReportNotifications.show('Текст',{duration:0});assert.equal(timers.size,0);
status.children[0].dispatchEvent(new Event('click'));assert.equal(status.hidden,true);
ReportNotifications.show('Текст');assert.equal(ReportNotifications.show('  '),false);
assert.equal(status.hidden,true);assert.equal(timers.size,0);
''')

    def test_hover_and_keyboard_focus_preserve_reading_time(self):
        self.run_notification_script(r'''
ReportNotifications.show('Текст');status.dispatchEvent(new Event('mouseenter'));assert.equal(timers.size,0);
status.dispatchEvent(new Event('mouseleave'));assert.equal(timers.size,1);
status.dispatchEvent(new Event('focusin'));assert.equal(timers.size,0);
const focusout=new Event('focusout');Object.defineProperty(focusout,'relatedTarget',{value:status.children[0]});
status.dispatchEvent(focusout);assert.equal(timers.size,0);
status.dispatchEvent(new Event('focusout'));assert.equal(timers.size,1);
expire();assert.equal(status.hidden,true);
''')

    def test_toast_width_and_player_offset_are_shared(self):
        self.assertIn('width: max-content;', REPORT_NOTIFICATIONS_CSS)
        self.assertIn('max-width: min(460px, calc(100vw - 32px));', REPORT_NOTIFICATIONS_CSS)
        self.assertIn('var(--player-height, 0px)', REPORT_NOTIFICATIONS_CSS)
        self.assertIn('13px/1.55', REPORT_NOTIFICATIONS_CSS)

    def test_reload_notice_is_consumed_once_and_storage_denial_falls_back(self):
        self.run_notification_script(r'''
const data=new Map();
globalThis.sessionStorage={setItem:(key,value)=>data.set(key,value),getItem:key=>data.get(key),removeItem:key=>data.delete(key)};
assert.equal(ReportNotifications.showOnNextLoad('Файл переименован.'),true);
assert.equal(status.hidden,true);assert.equal(data.size,1);
assert.equal(ReportNotifications.restoreOnLoad(),true);assert.equal(message.textContent,'Файл переименован.');
assert.equal(data.size,0);assert.equal(ReportNotifications.restoreOnLoad(),false);
data.set('music-library-notification-v1','invalid json');
assert.equal(ReportNotifications.restoreOnLoad(),false);assert.equal(data.size,0);
data.set('music-library-notification-v1',JSON.stringify({message:'Старое',created:Date.now()-300001}));
assert.equal(ReportNotifications.restoreOnLoad(),false);assert.equal(message.textContent,'Файл переименован.');
globalThis.sessionStorage={setItem:()=>{throw new Error('denied');},getItem:()=>{throw new Error('denied');}};
assert.equal(ReportNotifications.showOnNextLoad('Готово'),false);assert.equal(message.textContent,'Готово');
assert.equal(ReportNotifications.restoreOnLoad(),false);
''')


if __name__ == '__main__':
    unittest.main()
