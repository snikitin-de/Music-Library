"""Run the genre controller against a deterministic browser geometry boundary."""
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from report_genres import GENRES_JS


DOM = r"""
const assert = require('node:assert/strict');
const document = {activeElement: null};
let resize, reducedMotion = false;
const window = {
  matchMedia: () => ({matches: reducedMotion}),
  addEventListener() {}, removeEventListener() {},
};
const ResizeObserver = class {
  constructor(callback) { resize = callback; }
  observe() {} disconnect() {}
};
const getComputedStyle = () => ({scrollPaddingInlineStart: '40px'});
function element() {
  const listeners = new Map(), attributes = new Map();
  return {hidden: false, style: {visibility: '', setProperty(name,value) {this[name]=value;}}, tabIndex: 0,
    addEventListener(name,fn) {if (!listeners.has(name)) listeners.set(name,[]); listeners.get(name).push(fn);},
    removeEventListener(name,fn) {listeners.set(name,(listeners.get(name)||[]).filter(item=>item!==fn));},
    emit(name,event={}) {(listeners.get(name)||[]).forEach(fn=>fn(event));},
    getAttribute(name) {return attributes.get(name) ?? null;},
    setAttribute(name,value) {attributes.set(name,String(value)); if(name==='tabindex') this.tabIndex=Number(value);},
    removeAttribute(name) {attributes.delete(name); if(name==='tabindex') this.tabIndex=0;},
    focus() {if(this.style.visibility!=='hidden') document.activeElement=this;},
  };
}
function fixture(width=300, sizes=[80,80,80,80,80]) {
  const rail=element(), previous=element(), next=element();
  rail.clientWidth=width; rail.clientLeft=0; rail.scrollLeft=0;
  rail.getBoundingClientRect=()=>({left:100,right:100+rail.clientWidth,width:rail.clientWidth});
  previous.getBoundingClientRect=()=>({left:100,right:132,width:32});
  next.getBoundingClientRect=()=>({left:100+rail.clientWidth-32,right:100+rail.clientWidth,width:32});
  rail.children=sizes.map(size=>Object.assign(element(),{naturalWidth:size}));
  function chipWidth(chip) {return Math.min(chip.naturalWidth,parseFloat(rail.style['--genre-chip-max-width'])||rail.clientWidth);}
  function offset(chip) {let left=0; for(const item of rail.children) {if(item===chip) break; left+=chipWidth(item)+8;} return left;}
  Object.defineProperty(rail,'scrollWidth',{get:()=>rail.children.reduce((sum,chip)=>sum+chipWidth(chip)+8, -8)});
  rail.children.forEach(chip=>{
    chip.matches=selector=>selector==='.music-genre';
    chip.closest=selector=>selector==='.music-genre' ? chip : null;
    chip.getBoundingClientRect=()=>({left:100+offset(chip)-rail.scrollLeft,right:100+offset(chip)+chipWidth(chip)-rail.scrollLeft,width:chipWidth(chip)});
  });
  rail.querySelectorAll=()=>rail.children;
  rail.contains=chip=>rail.children.includes(chip);
  rail.scrollTo=options=>{rail.lastScroll=options;rail.scrollLeft=Math.max(0,Math.min(options.left,rail.scrollWidth-rail.clientWidth));rail.emit('scroll');};
  const controller=setupWholeGenreRail(rail,previous,next);
  return {rail,previous,next,controller,chips:rail.children};
}
function shown(f) {return f.chips.map(chip=>chip.style.visibility!=='hidden');}
function key(target,name) {let prevented=false;target.emit('keydown',{key:name,target:document.activeElement,preventDefault(){prevented=true;}});return prevented;}
"""


class WholeGenreRailTests(unittest.TestCase):
    def run_js(self, body):
        result = subprocess.run(['node', '-'], input=GENRES_JS + DOM + body,
                                text=True, encoding='utf-8', capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_partial_chip_is_hidden_without_changing_layout_and_revealed_by_scroll(self):
        self.run_js(r"""
const f=fixture();
assert.deepEqual(shown(f),[true,true,true,false,false]);
assert.equal(f.rail.scrollWidth,432,'Hiding a chip must preserve the scrollable content width');
assert.equal(f.chips[3].getAttribute('aria-hidden'),'true');
assert.equal(f.chips[3].tabIndex,-1);
f.rail.scrollTo({left:132});
assert.deepEqual(shown(f),[false,false,true,true,true]);
assert.equal(f.chips[3].getAttribute('aria-hidden'),null);
assert.equal(f.chips[3].tabIndex,0);
assert.equal(f.previous.hidden,false);assert.equal(f.next.hidden,true);
""")

    def test_fractional_geometry_and_arrow_overlap_never_show_clipped_chips(self):
        self.run_js(r"""
const f=fixture(300,[80,80,84.25,80]);
assert.deepEqual(shown(f),[true,true,false,false],'.25px over the safe right boundary is clipped');
f.rail.scrollTo({left:1});
assert.equal(f.previous.hidden,false);
assert.equal(f.chips[0].style.visibility,'hidden','The previous arrow covers the first chip');
const allFit=fixture(256,[80,80,80]);
assert.deepEqual(shown(allFit),[true,true,true],'Exact edge contact is fully visible');
assert.equal(allFit.previous.hidden,true);assert.equal(allFit.next.hidden,true);
""")

    def test_arrow_paging_reaches_both_ends_and_honors_reduced_motion(self):
        self.run_js(r"""
const f=fixture(300,[80,80,80,80,80,80,80,80]);
reducedMotion=true;
for(let i=0;i<10&&!f.next.hidden;i++) f.controller.turn(1);
assert.equal(f.next.hidden,true);assert.equal(f.chips.at(-1).style.visibility,'');
assert.equal(f.rail.lastScroll.behavior,'instant');
reducedMotion=false;f.controller.turn(-1);
assert.equal(f.rail.lastScroll.behavior,'smooth');
for(let i=0;i<10&&!f.previous.hidden;i++) f.controller.turn(-1);
assert.equal(f.previous.hidden,true);assert.equal(f.chips[0].style.visibility,'');
""")

    def test_keyboard_reveals_hidden_genres_and_keeps_focus_on_visible_controls(self):
        self.run_js(r"""
const f=fixture();f.chips[2].focus();
assert.equal(key(f.rail,'ArrowRight'),true);
assert.equal(document.activeElement,f.chips[3]);
assert.notEqual(f.chips[3].style.visibility,'hidden');
assert.equal(f.rail.lastScroll.behavior,'instant','Keyboard focus cannot wait for an animation');
key(f.rail,'End');assert.equal(document.activeElement,f.chips[4]);
key(f.rail,'Home');assert.equal(document.activeElement,f.chips[0]);
assert.equal(key(f.rail,'Enter'),false,'Native button activation is preserved');
f.next.focus();f.controller.turn(1);
assert.equal(document.activeElement,f.previous,'A disappearing arrow transfers focus to its remaining peer');
""")

    def test_resize_and_new_chips_refresh_visibility(self):
        self.run_js(r"""
const f=fixture();f.rail.clientWidth=500;resize();
assert.deepEqual(shown(f),[true,true,true,true,true]);
f.rail.clientWidth=180;resize();
assert.deepEqual(shown(f),[true,false,false,false,false]);
f.rail.clientWidth=0;resize();assert.deepEqual(shown(f),[false,false,false,false,false]);
f.rail.clientWidth=300;resize();assert.deepEqual(shown(f),[true,true,true,false,false]);
f.chips[0].naturalWidth=220;f.controller.refresh();
assert.equal(f.chips[1].style.visibility,'hidden','Updated chip widths are measured again');
""")

    def test_oversize_genre_still_can_be_revealed_between_arrows(self):
        self.run_js(r"""
const f=fixture(300,[80,600,80,80,80]);
f.chips[0].focus();key(f.rail,'ArrowRight');
assert.equal(document.activeElement,f.chips[1]);
assert.notEqual(f.chips[1].style.visibility,'hidden');
const bounds=f.chips[1].getBoundingClientRect();
assert.ok(bounds.left>=140&&bounds.right<=360,'The entire chip lies outside both arrow areas');
""")
