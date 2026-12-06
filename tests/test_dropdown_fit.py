"""下拉菜单不能被面板裁掉（2026-12-06）。

「工具 ▾」「更多 ▾」的菜单默认贴着按钮右缘往左展开。1920 宽的窗口里「更多 ▾」落在行的最左边，菜单伸出面板左缘、
被面板的「溢出隐藏」裁掉一半：只看得见一小块空白，「回收站」「重复清理」这些入口看不见也点不到。
（之前的走查都是直接调用打开面板的函数，没走过「点菜单项」这条路，所以一直没发现；录介绍视频时才撞上。）

修法：菜单打开时量一下，伸出会裁它的那一级（横向溢出不是 visible 的最近祖先）就改成左对齐。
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
  this.getBoundingClientRect=function(){return {left:this.l,right:this.r}}}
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
        self.assertEqual(styles[0], {'left': '0', 'right': 'auto'}, styles)
        self.assertEqual(styles[1], {'left': '', 'right': ''}, '在面板里的菜单不动：%s' % styles[1])
        self.assertEqual(styles[2], {'left': 'auto', 'right': '0'}, styles)
        self.assertEqual(styles[3], {'left': '', 'right': ''}, '正好贴边不算伸出去：%s' % styles[3])
        self.assertEqual(styles[4], {'left': '0', 'right': 'auto'}, '两边都伸出：先保证左边在面板里：%s' % styles[4])

    def test_no_clipping_ancestor_and_missing_menu_are_harmless(self):
        r = _run(_fit_js() + """
var log=[];
var document={body:{}};
function getComputedStyle(el){return {overflowX:'visible'}}
function menuWithin(){var m={style:{},parentElement:{parentElement:document.body},getBoundingClientRect:function(){log.push('rect');return {left:10,right:200}}};fitDropdown(m);return m.style}
var nothing=(fitDropdown(null),{});
console.log(JSON.stringify([menuWithin(),log,nothing]));
""")
        self.assertEqual(r, [{'left': '', 'right': ''}, [], {}], '没有会裁它的祖先时不改对齐、也不必量坐标：%s' % r)

    def test_both_menus_are_fitted_when_they_open(self):
        script = _script()
        for var, menu in (('bt', 'tm'), ('bm', 'mm')):          # bt/bm 是两个按钮，tm/mm 是对应的菜单
            m = re.search(r"if\(%s\)%s\.onclick=function\(e\)\{[^\n]*\};" % (var, var), script)
            self.assertIsNotNone(m, '找不到 %s 的点击处理' % var)
            self.assertIn("%s.style.display=open?'none':'block';if(!open)fitDropdown(%s)" % (menu, menu), m.group(0))


if __name__ == '__main__':
    unittest.main()
