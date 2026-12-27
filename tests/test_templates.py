"""模板静态完整性：id 不重复、脚本里 getElementById 指到的元素必须存在。

起因（2026-11-29 x86 真机验证）：login.html 里《隐私政策》《用户协议》两个链接的 id 各出现两次
（授权面板一组、登录表单一组），而语言切换脚本用 getElementById 只改得到第一组——切到英文后，
登录表单下面那两个链接还是中文。这类问题运行时不报错、接口测试也测不到，只能靠静态检查钉住。
"""
import collections
import json
import os
import re
import shutil
import subprocess
import unittest


REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
TEMPLATE_DIR = os.path.join(REPO, 'app', 'templates')


def _templates():
    return sorted(name for name in os.listdir(TEMPLATE_DIR) if name.endswith('.html'))


def _read(name):
    with open(os.path.join(TEMPLATE_DIR, name), encoding='utf-8') as f:
        return f.read()


def _static_ids(html):
    """写在 HTML 里的 id；JS 拼接串里的（含引号或加号）不算。"""
    ids = re.findall(r'\bid="([^"]+)"', html)
    return [i for i in ids if not re.search(r"['+\"]", i)]


class TemplateIntegrityTests(unittest.TestCase):

    def test_templates_are_present(self):
        self.assertIn('login.html', _templates())
        self.assertIn('index.html', _templates())

    def test_no_duplicate_ids(self):
        for name in _templates():
            with self.subTest(template=name):
                counts = collections.Counter(_static_ids(_read(name)))
                self.assertEqual([i for i, n in counts.items() if n > 1], [],
                                 'id 重复时 getElementById 只拿得到第一个，其余的同名元素脚本管不到')

    def test_getelementbyid_targets_exist(self):
        for name in _templates():
            with self.subTest(template=name):
                html = _read(name)
                ids = set(_static_ids(html))
                missing = sorted(t for t in set(re.findall(r"getElementById\('([^']+)'\)", html)) if t not in ids)
                self.assertEqual(missing, [], "脚本按 id 取的元素在模板里不存在")

    def test_switching_project_shows_progress_and_blocks_reentry(self):
        # 打开工程偶发会慢到几十秒：期间要有状态提示、下拉要禁用，结束（成功或失败）后恢复
        html = _read('index.html')
        self.assertIn("if(ED_OPENING)return;", html)
        self.assertIn("sel.disabled=true;", html)
        self.assertIn("sv.textContent='正在打开…'", html)
        self.assertIn("ED_OPENING=false;sel.disabled=false;", html)
        self.assertIn("'正在打开…':'Opening…'", html)

    def test_trash_panel_has_a_ui_entry(self):
        # 回收站面板（恢复 / 彻底删除 / 清空）从引入起就没有任何界面入口：删除到回收站的文件没法在应用里找回
        html = _read('index.html')
        self.assertIn('<button id="bTrash" class="menu-item">回收站</button>', html)
        self.assertIn("$('bTrash').onclick=function(){closeMenus();openTrash()};", html)
        self.assertIn("var btr=$('bTrash');if(btr)btr.textContent=tr('trashBtn');", html)

    def test_login_legal_links_are_translated_in_both_places(self):
        # 登录页的协议链接在授权面板和登录表单里各一组：两组都要跟着语言切换
        html = _read('login.html')
        self.assertEqual(len(re.findall(r'<a class="lnkPrivacy"', html)), 2)
        self.assertEqual(len(re.findall(r'<a class="lnkTerms"', html)), 2)
        self.assertIn("querySelectorAll('.lnkPrivacy').forEach", html)
        self.assertIn("querySelectorAll('.lnkTerms').forEach", html)
        # 两个链接中间的「与」也要跟着切：写死中文的话英文界面会读到「Privacy Policy与User Agreement」
        self.assertEqual(len(re.findall(r'<span class="lnkAnd">', html)), 2)
        self.assertIn("querySelectorAll('.lnkAnd').forEach", html)
        self.assertNotIn(' rel="noopener">《隐私政策》</a>与<a', html)
        self.assertNotIn("getElementById('lnkPrivacy')", html)
        self.assertNotIn("getElementById('lnkTerms')", html)
        for cls, path in (('lnkPrivacy', '/privacy'), ('lnkTerms', '/terms')):
            for href in re.findall(r'<a class="%s" href="([^"]+)"' % cls, html):
                self.assertEqual(href, path)

    def test_login_form_is_shown_only_after_its_mode_is_known(self):
        # 全新安装点「同意并继续」之后，表单原来先按「登录」显示、等 auth-state 回来才变成「设置密码」
        # （2026-12-26 ARM 实测：请求往返的这一小会儿看得到「登录」，远程访问时更久）。
        # 现在先按页面加载时拿到的 auth-state 显示；还没拿到就等取回来再显示。
        html = _read('login.html')
        found = re.search(r'function showForm\(\)\{[\s\S]*?\n\}\n', html)
        self.assertIsNotNone(found, 'login.html 里找不到 showForm')
        code = re.sub(r'//[^\n]*', '', found.group(0))          # 只看代码，注释里写的不算
        self.assertIn("if(AUTH){setMode(AUTH);apply();box.style.display='block'}", code)
        self.assertEqual(code.count("box.style.display='block'"), 2,
                         '表单只在这两处显示：按已知状态显示的那一处，和等 auth-state 回来（或超时）之后的那一处')
        self.assertRegex(code, r"reveal=function\(\)\{if\(shown\)return;shown=true;box\.style\.display='block'\}",
                         '取到 auth-state 之后才显示表单，而且只显示一次')
        self.assertLess(code.index('setMode(AUTH)'), code.index("box.style.display='block'"))
        self.assertIn('setTimeout(reveal,1500)', code, 'auth-state 迟迟不回来时也要把表单显示出来')
        self.assertIn("fetch('/api/auth-state').then(function(r){return r.json()})"
                      ".then(function(d){setMode(d);apply()}).catch(function(){apply()}).then(reveal)", code)
        self.assertRegex(html, r"fetch\('/api/auth-state'\)\.then\(function\(r\)\{return r\.json\(\)\}\)\.then\(function\(d\)\{\n  AUTH=d;",
                         '页面加载时拿到的那份 auth-state 要记下来')
        self.assertNotRegex(html, r"var box=document\.getElementById\('formBox'\);box\.style\.display='block'",
                            '不能一进 showForm 就把表单显示出来')

    def test_login_subtitle_follows_the_mode_when_language_changes(self):
        # 「设置密码」那一种的副标题是提示语（「设置 Web 访问密码以开始使用」）。原来只在定下模式时写一次，
        # 切一次语言就被 apply() 换回普通副标题了。
        code = re.sub(r'//[^\n]*', '', _read('login.html'))
        self.assertIn("document.getElementById('sub').textContent=MODE==='setup'?t('hint'):t('sub');", code)
        self.assertNotIn("if(MODE==='setup'){document.getElementById('sub').textContent=t('hint')}", code)

class I18nKeyTests(unittest.TestCase):
    """主界面的文案靠 tr('键') 查 TEXT.zh / TEXT.en 两张表。键不存在时 tr() 直接把键名当文字显示。

    2026-11-30 实测：标签对话框的三个弹窗标题显示成「tagTitle」、自动选片的状态显示成「N asDone」、
    导出入选完成的提示显示成「exportZipped」——中英文界面都受影响。这里把全部 tr('键') 的字面量键
    和两张表对一遍。
    """

    @classmethod
    def _keys(cls):
        html = _read('index.html')
        table = re.search(r'var TEXT\s*=\s*\{[\s\S]*?\n\};\n', html).group(0)
        if shutil.which('node') is None:
            raise unittest.SkipTest('node is not installed in this environment')
        out = subprocess.run(['node', '-e', table + '\nconsole.log(JSON.stringify({zh:Object.keys(TEXT.zh),en:Object.keys(TEXT.en)}));'],
                             capture_output=True, text=True, check=True).stdout
        return html, json.loads(out)

    def test_every_tr_key_exists_in_both_languages(self):
        html, keys = self._keys()
        zh, en = set(keys['zh']), set(keys['en'])
        # 只取字面量键：tr('key') / tr('key',{…})；tr('prefix'+n) 这种动态拼接的不算
        used = set(re.findall(r"\btr\('([A-Za-z0-9_]+)'\s*[,)]", html))
        self.assertGreater(len(used), 200)
        self.assertEqual(sorted(used - zh), [], 'tr() 用到、但中文表里没有的键（界面会把键名当文字显示）')
        self.assertEqual(sorted(used - en), [], 'tr() 用到、但英文表里没有的键')

    def test_both_languages_have_the_same_keys(self):
        _, keys = self._keys()
        zh, en = set(keys['zh']), set(keys['en'])
        self.assertEqual(sorted(zh - en), [])
        self.assertEqual(sorted(en - zh), [])

    def test_no_translation_is_the_raw_key(self):
        # 占位写法（值=键名）等于没翻译
        html, _ = self._keys()
        table = re.search(r'var TEXT\s*=\s*\{[\s\S]*?\n\};\n', html).group(0)
        bare = [key for key, value in re.findall(r"([A-Za-z0-9_]+):'((?:[^'\\]|\\.)*)'", table) if key and key == value]
        self.assertEqual(bare, [], '文案就是键名本身（等于没翻译）')


if __name__ == '__main__':
    unittest.main()
