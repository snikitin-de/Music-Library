import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from report_dialogs import REPORT_DIALOGS_JS


class ReportDialogsTests(unittest.TestCase):
    def test_confirmation_waits_for_choice_and_queues_requests_without_inserting_html(self):
        script = r'''
const assert=require('node:assert/strict');
class Element extends EventTarget {
  constructor(){super();this.dataset={};this.value='';this.isConnected=true;}
  focus(){document.activeElement=this;}
  select(){}
  showModal(){assert.equal(this.open,true, 'showModal called only after setup');}
  close(value=''){this.returnValue=value;this.open=false;this.dispatchEvent(new Event('close'));}
}
const ids=['reportActionDialog','reportActionTitle','reportActionMessage','reportActionInputRow','reportActionInputLabel','reportActionInput','reportActionConfirm','reportActionCancel','reportActionClose'];
const elements=Object.fromEntries(ids.map(id=>[id,new Element()]));
elements.reportActionDialog.showModal=function(){assert.ok(!this.open);this.open=true;};
globalThis.document=Object.assign(new EventTarget(),{getElementById:id=>elements[id],activeElement:new Element()});
''' + REPORT_DIALOGS_JS + r'''
(async()=>{
  let resolved=false;
  const first=ReportDialog.confirm('<img src=x onerror=alert(1)>',{title:'Карантин',confirmText:'В карантин'});
  first.then(()=>resolved=true);
  await new Promise(setImmediate);
  assert.equal(resolved,false);assert.equal(elements.reportActionDialog.open,true);
  assert.equal(elements.reportActionMessage.textContent,'<img src=x onerror=alert(1)>');
  assert.equal(elements.reportActionTitle.textContent,'Карантин');
  assert.equal(elements.reportActionConfirm.textContent,'В карантин');
  const second=ReportDialog.confirm('Следующее действие');
  elements.reportActionCancel.dispatchEvent(new Event('click'));
  assert.equal(await first,false);
  await new Promise(setImmediate);
  assert.equal(elements.reportActionMessage.textContent,'Следующее действие');
  elements.reportActionDialog.close('confirm');assert.equal(await second,true);
  const prompt=ReportDialog.prompt('Номер варианта',{defaultValue:'1'});
  await new Promise(setImmediate);
  assert.equal(elements.reportActionInputRow.hidden,false);
  elements.reportActionInput.value='3';elements.reportActionDialog.close('confirm');
  assert.equal(await prompt,'3');
  const cancelled=ReportDialog.prompt('Выбор');await new Promise(setImmediate);
  elements.reportActionClose.dispatchEvent(new Event('click'));assert.equal(await cancelled,null);
  const escape=ReportDialog.confirm('Отмена по Escape');await new Promise(setImmediate);
  elements.reportActionDialog.close();assert.equal(await escape,false);
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
