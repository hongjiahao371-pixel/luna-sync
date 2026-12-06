"""下拉菜单不能被面板裁掉（2026-12-06）。

「工具 ▾」「更多 ▾」的菜单默认贴着按钮右缘往左展开。1920 宽的窗口里「更多 ▾」落在行的最左边，菜单伸出面板左缘、
被面板的「溢出隐藏」裁掉一半：只看得见一小块空白，「回收站」「重复清理」这些入口看不见也点不到。
（之前的走查都是直接调用打开面板的函数，没走过「点菜单项」这条路，所以一直没发现；录介绍视频时才撞上。）

修法：菜单打开时量一下，伸出会裁它的那一级（横向溢出不是 visible 的最近祖先）就改成左对齐。

纵向同理（2026-12-07 多分辨率巡检发现）：窗口矮（700 高）、工具栏折成好几行时，「工具 ▾」的菜单底部伸出面板 6 像素，
最后一项露不全。现在量到下面放不下：上面放得下就往上弹，放不下就整体上移到贴着面板底边。
这里把页面脚本里的函数抽出来放在 node 里跑，坐标由测试给。
"""
import json
import os
import re
import shutil
import subprocess
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
# LUNA_TEST_TEMPLATE：换一份模板来跑（做反向对照用：拿去掉修复的版本跑，测试必须失败）
TEMPLATE = os.environ.get('LUNA_TEST_TEMPLATE') or os.path.join(REPO, 'app', 'templates', 'index.html')


def _script():
    with open(TEMPLATE, encoding='utf-8') as f:
        html = f.read()
    return re.search(r'(?s)<script(?![^>]*src=)[^>]*>(.*?)</script>', html).group(1)


def _fit_js():
    script = _script()
    i = script.index('function fitDropdown(menu){')
    return script[i:script.index('\n}\n', i) + 3]


STUBS = r"""
// 最小的 DOM 替身：菜单有两个祖先（toolbar 不裁、panel 裁），坐标由测试给；style 只记 left / right
function El(name,left,right,overflowX,parent){this.name=name;this.l=left;this.r=right;this.ox=overflowX;this.parentElement=parent;this.style={};
  this.getBoundingClientRect=function(){return {left:this.l,right:this.r,top:100,bottom:300,height:200}}}
var BODY=new El('body',0,0,'visible',null),document={body:BODY};
var panel=new El('panel',344,1906,'hidden',BODY),toolbar=new El('toolbar',365,1885,'visible',panel),dropdown=new El('dropdown',365,427,'visible',toolbar);
function getComputedStyle(el){return {overflowX:el.ox}}
function run(left,right){
  var menu=new El('menu',left,right,'visible',dropdown);
  // 菜单宽 172：右对齐时右缘贴按钮右缘，左对齐时左缘贴按钮左缘
  menu.getBoundingClientRect=function(){
    if(menu.style.left==='0'&&menu.style.right==='auto')return {left:dropdown.l,right:dropdown.l+172};
    if(menu.style.left==='auto'&&menu.style.right==='0')return {left:dropdown.r-172,right:dropdown.r};
    return {left:left,right:right};
  };
  fitDropdown(menu);return menu.style;
}
var CASES=[[255,427],[844,1016],[1790,1962],[344,516],[255,1962]];
console.log(JSON.stringify(CASES.map(function(c){return run(c[0],c[1])})));
"""


def _run(body):
    if shutil.which('node') is None:
        raise unittest.SkipTest('node is not installed in this environment')
    out = subprocess.run(['node', '-e', body], capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise AssertionError(out.stderr[-1500:])
    return json.loads(out.stdout.strip().splitlines()[-1])


class DropdownFitTests(unittest.TestCase):

    def test_a_menu_sticking_out_of_the_panel_turns_left_aligned(self):
        styles = _run(_fit_js() + STUBS)
        self.assertEqual(styles[0], {'left': '0', 'right': 'auto', 'top': '', 'bottom': '', 'maxHeight': ''}, styles)
        self.assertEqual(styles[1], {'left': '', 'right': '', 'top': '', 'bottom': '', 'maxHeight': ''}, '在面板里的菜单不动：%s' % styles[1])
        self.assertEqual(styles[2], {'left': 'auto', 'right': '0', 'top': '', 'bottom': '', 'maxHeight': ''}, styles)
        self.assertEqual(styles[3], {'left': '', 'right': '', 'top': '', 'bottom': '', 'maxHeight': ''}, '正好贴边不算伸出去：%s' % styles[3])
        self.assertEqual(styles[4], {'left': '0', 'right': 'auto', 'top': '', 'bottom': '', 'maxHeight': ''}, '两边都伸出：先保证左边在面板里：%s' % styles[4])

    def test_no_clipping_ancestor_and_missing_menu_are_harmless(self):
        r = _run(_fit_js() + """
var log=[];
var document={body:{}};
function getComputedStyle(el){return {overflowX:'visible',overflowY:'visible'}}
function menuWithin(){var m={style:{},parentElement:{parentElement:document.body},getBoundingClientRect:function(){log.push('rect');return {left:10,right:200}}};fitDropdown(m);return m.style}
var nothing=(fitDropdown(null),{});
console.log(JSON.stringify([menuWithin(),log,nothing]));
""")
        self.assertEqual(r, [{'left': '', 'right': '', 'top': '', 'bottom': '', 'maxHeight': ''}, [], {}], '没有会裁它的祖先时不改对齐、也不必量坐标：%s' % r)

    VERTICAL = r"""
// 纵向：面板（会裁）、按钮、菜单三层；菜单默认在按钮下方 6px，设了 style.top / style.bottom 之后位置跟着变
function El(name,top,bottom,overflowY,parent){this.name=name;this.t=top;this.b=bottom;this.oy=overflowY;this.ox=overflowY;this.parentElement=parent;this.style={};
  this.getBoundingClientRect=function(){return {left:0,right:300,top:this.t,bottom:this.b,height:this.b-this.t}}}
var BODY=new El('body',0,700,'visible',null);
var document={body:BODY};
function getComputedStyle(el){return {overflowX:el.ox,overflowY:el.oy}}
function run(panelTop,panelBottom,btnTop,btnBottom,menuH){
  var panel=new El('panel',panelTop,panelBottom,'hidden',BODY),dropdown=new El('dropdown',btnTop,btnBottom,'visible',panel),menu=new El('menu',0,0,'visible',dropdown);
  var bt=dropdown.getBoundingClientRect(),rb=panel.getBoundingClientRect();
  var h=function(){return menu.style.maxHeight!==''?Math.min(menuH,parseFloat(menu.style.maxHeight)):menuH};
  menu.getBoundingClientRect=function(){var top=menu.style.bottom!==''?bt.top-6-h():(menu.style.top!==''?bt.top+parseFloat(menu.style.top):bt.bottom+6);
    return {left:0,right:172,top:top,bottom:top+h(),height:h()}};
  fitDropdown(menu);
  var m=menu.getBoundingClientRect();
  return {style:menu.style,top:Math.round(m.top),bottom:Math.round(m.bottom),panel:[rb.top,rb.bottom]};
}
var CASES=[[186,646,245,277,387],[100,500,470,500,200],[186,900,245,277,387],[186,646,245,277,700],[186,646,600,632,120]];
console.log(JSON.stringify(CASES.map(function(c){return run(c[0],c[1],c[2],c[3],c[4])})));
"""

    def test_a_menu_sticking_out_at_the_bottom_is_kept_inside_the_panel(self):
        out = _run(_fit_js() + self.VERTICAL)
        # 1100×700 的「工具 ▾」：菜单高 387，按钮在 245~277，面板 186~646。上面放不下 → 整体上移到贴着面板底边（留 8px）
        self.assertEqual(out[0]['style'], {'left': '', 'right': '', 'top': '6px', 'bottom': '', 'maxHeight': ''}, out[0])
        self.assertEqual(out[0]['bottom'], 646 - 8, out[0])
        self.assertGreaterEqual(out[0]['top'], out[0]['panel'][0], out[0])

    def test_a_menu_near_the_bottom_of_the_panel_opens_upwards_when_there_is_room(self):
        out = _run(_fit_js() + self.VERTICAL)
        self.assertEqual(out[1]['style'], {'left': '', 'right': '', 'top': 'auto', 'bottom': 'calc(100% + 6px)', 'maxHeight': ''}, out[1])
        self.assertEqual(out[1]['bottom'], 470 - 6, out[1])                 # 菜单底边在按钮上方 6px
        self.assertGreaterEqual(out[1]['top'], out[1]['panel'][0], out[1])

    def test_a_menu_that_fits_below_is_left_alone(self):
        out = _run(_fit_js() + self.VERTICAL)
        self.assertEqual(out[2]['style'], {'left': '', 'right': '', 'top': '', 'bottom': '', 'maxHeight': ''}, out[2])
        self.assertEqual(out[2]['top'], 277 + 6, out[2])

    def test_a_menu_taller_than_the_panel_is_capped_to_the_panel_height_and_scrolls_inside(self):
        """选中已保存的项目后「工具 ▾」有十几项（512px 高），700 高的窗口里面板只有 460px：光靠上移放不下，
        要限高到面板的高度（上下各留 8px）、菜单里面滚动"""
        case = _run(_fit_js() + self.VERTICAL + "console.log(JSON.stringify(run(186,646,245,277,512)));")   # 最后一行输出的是这一个情形
        self.assertEqual(case['style'], {'left': '', 'right': '', 'top': '-51px', 'bottom': '', 'maxHeight': '444px'}, case)
        self.assertEqual((case['top'], case['bottom']), (186 + 8, 646 - 8), case)   # 上下都贴着面板（留 8px）

    def test_a_short_menu_near_the_bottom_is_just_shifted_up_a_little(self):
        out = _run(_fit_js() + self.VERTICAL)
        # 按钮在 600~632，菜单高 120：默认 638~758，伸出面板（到 646）。上面放得下（600 - 120 - 14 ≥ 186）→ 往上弹
        self.assertEqual(out[4]['style'], {'left': '', 'right': '', 'top': 'auto', 'bottom': 'calc(100% + 6px)', 'maxHeight': ''}, out[4])

    def test_both_menus_are_fitted_when_they_open(self):
        script = _script()
        for var, menu in (('bt', 'tm'), ('bm', 'mm')):          # bt/bm 是两个按钮，tm/mm 是对应的菜单
            m = re.search(r"if\(%s\)%s\.onclick=function\(e\)\{[^\n]*\};" % (var, var), script)
            self.assertIsNotNone(m, '找不到 %s 的点击处理' % var)
            self.assertIn("%s.style.display=open?'none':'block';if(!open)fitDropdown(%s)" % (menu, menu), m.group(0))


if __name__ == '__main__':
    unittest.main()
